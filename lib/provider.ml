module Caps = Mcp_caps
module Utf8 = Seekwright_text.Utf8

type search_query = Model.search_query
type name = string

type error_kind = Failure | Quota

type error = { provider : string; kind : error_kind; message : string; retryable : bool }

let provider_error ?(retryable = true) ~provider message =
  { provider; kind = Failure; message; retryable }

let quota_exhausted ~provider ?(message = "quota exhausted") () =
  { provider; kind = Quota; message; retryable = false }

let render_error e = e.provider ^ ": " ^ e.message

let auth_error ~provider =
  provider_error ~retryable:false ~provider "authentication rejected (check API key)"

let http_status_error ~provider code = provider_error ~provider (Printf.sprintf "HTTP %d" code)

let timeout_error ~provider = provider_error ~provider "request timed out"
let network_error ~provider = provider_error ~provider "network error"

let unsupported_image_search ~provider =
  provider_error ~retryable:false ~provider "image search is not supported by this provider"

let transport_error ~provider (failure : Caps.Error.t) =
  match Caps.Error.kind failure with
  | Caps.Error.Timeout -> timeout_error ~provider
  | Caps.Error.Denied | Invalid | Unavailable | Failed -> network_error ~provider

let decode_json_object ~provider body =
  let malformed = provider_error ~provider "malformed JSON response" in
  match try Ok (Yojson.Safe.from_string body) with Yojson.Json_error _ -> Error malformed with
  | Error e -> Error e
  | Ok json -> ( match json with `Assoc _ -> Ok json | _ -> Error malformed)

let normalise text = String.concat " " (Utf8.split_whitespace text)

let rstrip text = Utf8.rstrip text

let clip text limit =
  (* Prefer sentence boundary if it covers more than half of limit; otherwise ellipsis. *)
  if Utf8.count text <= limit then text
  else begin
    let chars = Utf8.slices text in
    let n = Array.length chars in
    let window = min (limit + 1) n in
    let is_boundary a b = (a = "." || a = "!" || a = "?") && b = " " in
    let rec last_boundary k found =
      if k + 1 >= window then found
      else if is_boundary chars.(k) chars.(k + 1) then last_boundary (k + 1) (Some k)
      else last_boundary (k + 1) found
    in
    let join count = String.concat "" (Array.to_list (Array.sub chars 0 (min count n))) in
    match last_boundary 0 None with
    | Some k when k > limit / 2 -> join (k + 1)
    | _ -> rstrip (join limit) ^ "…"
  end

let truncate_snippet text limit =
  match text with
  | None -> (None, None)
  | Some text ->
      let normal = normalise text in
      (Some (clip normal limit), Some (Utf8.count normal))

let truncate_text text limit =
  match text with
  | None -> (None, false, None)
  | Some text ->
      let normal = normalise text in
      if normal = "" then (None, false, None)
      else
        let clipped = clip normal limit in
        (Some clipped, clipped <> normal, Some (Utf8.count normal))

let ignored_constraints (q : search_query) ~domains ~dates ~geo ~language ~safety
    ~drops_exclude_domains =
  let missing = ref [] in
  let add token = missing := token :: !missing in
  if (not domains) && (q.Model.include_domains <> [] || q.Model.exclude_domains <> []) then
    add "domain";
  if drops_exclude_domains && q.Model.include_domains <> [] && q.Model.exclude_domains <> [] then
    add "exclude_domains while include_domains is set";
  if (not dates) && q.Model.recency <> None then add "dates";
  (match language with
  | None ->
      if (not geo) && (q.Model.country <> None || q.Model.language <> None) then
        add "country/language"
  | Some honours_language ->
      if (not geo) && q.Model.country <> None then add "country";
      if (not honours_language) && q.Model.language <> None then add "language");
  if (not safety) && q.Model.safe_search <> None then add "safe-search";
  if !missing = [] then None
  else
    Some
      (Printf.sprintf "cannot filter by %s; that constraint was ignored"
         (String.concat " or " (List.rev !missing)))

let site_filtered_query (q : search_query) =
  let parts =
    if q.include_domains = [] then []
    else
      let joined = String.concat " OR " (List.map (fun d -> "site:" ^ d) q.include_domains) in
      [ (if List.length q.include_domains > 1 then "(" ^ joined ^ ")" else joined) ]
  in
  String.concat " " ((q.Model.query :: parts) @ List.map (fun d -> "-site:" ^ d) q.exclude_domains)

module Json = struct
  let members json = match json with `Assoc fields -> Some fields | _ -> None
  let list json = match json with `List items -> Some items | _ -> None
  let string json = match json with `String text -> Some text | _ -> None

  let int json =
    match json with
    | `Int n -> Some n
    | `Intlit text -> int_of_string_opt text
    | `Float f ->
        if Float.is_finite f && Float.is_integer f && Float.abs f < 1e18 then Some (int_of_float f)
        else None
    | _ -> None

  let number json =
    match json with
    | `Int n -> Some (Float.of_int n)
    | `Intlit text -> (
        match Float.of_string_opt text with
        | Some f -> if Float.is_finite f then Some f else None
        | None -> None)
    | `Float f -> if Float.is_finite f then Some f else None
    | _ -> None

  let field key json =
    match members json with
    | Some fields -> ( match List.assoc_opt key fields with Some value -> value | None -> `Null)
    | None -> `Null

  let string_field key json = string (field key json)
  let int_field key json = int (field key json)

  let positive_int_field key json =
    match int_field key json with Some n when n >= 1 -> Some n | _ -> None

  let number_field key json = number (field key json)

  let is_true json = match json with `Bool true -> true | _ -> false
  let is_true_field key json = is_true (field key json)
end

module Net = struct
  type t = {
    request : Caps.Authority.Net.request -> (Caps.Authority.Net.response, Caps.Error.t) result;
  }

  let of_grant grant = { request = (fun req -> Caps.Authority.Net.request grant req) }
end

let policy_of_uri (uri : Uri.t) : Caps.Policy.endpoint =
  {
    Caps.Policy.scheme = (if Uri.scheme uri = Some "https" then `Https else `Http);
    host = (match Uri.host uri with Some host -> host | None -> "");
    port = Uri.port uri;
  }

(* Host extraction for redaction in logs and errors; query parameters may carry credentials. *)
let redact_url (url : string) : string =
  match Uri.host (Uri.of_string url) with Some host when host <> "" -> host | _ -> "?"

let escape_path_segment (value : string) : string =
  let unreserved = function
    | 'a' .. 'z' | 'A' .. 'Z' | '0' .. '9' | '_' | '.' | '-' | '~' -> true
    | _ -> false
  in
  let out = Buffer.create (String.length value * 3) in
  String.iter
    (fun c ->
      if unreserved c then Buffer.add_char out c
      else Buffer.add_string out (Printf.sprintf "%%%02X" (Char.code c)))
    value;
  Buffer.contents out

let is_ascii_digits s =
  let n = String.length s in
  n > 0
  &&
  let rec go i = if i >= n then true else s.[i] >= '0' && s.[i] <= '9' && go (i + 1) in
  go 0

let has_disallowed_url_chars s =
  let len = String.length s in
  let rec loop i =
    if i >= len then false
    else
      let c = s.[i] in
      let code = Char.code c in
      if code <= 0x20 || code = 0x7f || c = '<' || c = '>' then true else loop (i + 1)
  in
  loop 0 || Array.exists Utf8.is_python_space (Utf8.of_string s)

let has_bracket s = String.contains s '[' || String.contains s ']'

let valid_ipv6_hostport hostport =
  let n = String.length hostport in
  if n < 3 || hostport.[0] <> '[' then false
  else
    match String.index_opt hostport ']' with
    | None -> false
    | Some rb -> (
        let inside = String.sub hostport 1 (rb - 1) in
        let after = String.sub hostport (rb + 1) (n - rb - 1) in
        if has_bracket inside || has_bracket after then false
        else
          match Ipaddr.V6.of_string inside with
          | Error _ -> false
          | Ok _ -> (
              after = ""
              || String.length after > 1
                 && after.[0] = ':'
                 &&
                 let port_s = String.sub after 1 (String.length after - 1) in
                 is_ascii_digits port_s
                 &&
                 match int_of_string_opt port_s with
                 | Some p -> p >= 0 && p <= 65535
                 | None -> false))

(* URL fields are emitted unescaped on the wire, so reject control chars,
   whitespace, raw [<]/[>], and raw brackets outside an IPv6 literal host. *)
let http_url = function
  | None -> None
  | Some raw -> (
      let s = String.trim raw in
      let lower = String.lowercase_ascii s in
      let auth_start =
        if String.starts_with ~prefix:"https://" lower then Some 8
        else if String.starts_with ~prefix:"http://" lower then Some 7
        else None
      in
      match auth_start with
      | None -> None
      | Some start -> (
          if has_disallowed_url_chars s then None
          else
            let n = String.length s in
            let rec find_auth_end i =
              if i >= n then n
              else match s.[i] with '/' | '?' | '#' -> i | _ -> find_auth_end (i + 1)
            in
            let auth_end = find_auth_end start in
            let auth = String.sub s start (auth_end - start) in
            let rest = String.sub s auth_end (n - auth_end) in
            if has_bracket rest then None
            else
              let userinfo_ok, hostport =
                match String.rindex_opt auth '@' with
                | Some at ->
                    let userinfo = String.sub auth 0 at in
                    ( not (has_bracket userinfo),
                      String.sub auth (at + 1) (String.length auth - at - 1) )
                | None -> (true, auth)
              in
              if not userinfo_ok then None
              else
                let brackets_ok =
                  if String.length hostport > 0 && hostport.[0] = '[' then
                    valid_ipv6_hostport hostport
                  else not (has_bracket hostport)
                in
                if not brackets_ok then None
                else
                  let uri = Uri.of_string s in
                  match (Uri.scheme uri, Uri.host uri) with
                  | Some scheme, Some host
                    when (let ls = String.lowercase_ascii scheme in
                          ls = "http" || ls = "https")
                         && host <> "" ->
                      Some s
                  | _ -> None))

let parse_resolution raw =
  let s = String.trim raw in
  let n = String.length s in
  let rec find_sep i =
    if i >= n then None
    else if s.[i] = 'x' || s.[i] = 'X' then Some (i, 1)
    else if i + 1 < n && Char.code s.[i] = 0xc3 && Char.code s.[i + 1] = 0x97 then Some (i, 2)
    else find_sep (i + 1)
  in
  match find_sep 0 with
  | None -> None
  | Some (idx, width) -> (
      let left = String.trim (String.sub s 0 idx) in
      let right = String.trim (String.sub s (idx + width) (n - idx - width)) in
      if not (is_ascii_digits left && is_ascii_digits right) then None
      else
        match (int_of_string_opt left, int_of_string_opt right) with
        | Some w, Some h when w >= 1 && h >= 1 -> Some (w, h)
        | _ -> None)

type hit = { result : Model.result; uncapped_chars : int option }

type outcome = {
  provider : string;
  results : hit list;
  answer : string option;
  cost_usd : float option;
  notice : string option;
}

let to_provider_result o =
  {
    Model.provider = o.provider;
    results = List.map (fun (h : hit) -> h.result) o.results;
    answer = o.answer;
    cost_usd = o.cost_usd;
    notice = o.notice;
  }

(** {1 The adapter skeleton} *)

(* The caller's [max_results] is a promise about how many records the provider
   was asked for, not about how many survived parsing, so the slice happens
   before any validation: a record that fails to parse still spends a slot. *)
let take n items =
  let rec go count items acc =
    if count <= 0 then List.rev acc
    else match items with [] -> List.rev acc | item :: rest -> go (count - 1) rest (item :: acc)
  in
  go n items []

(* The four branches every vendor's status mapping spells, with the vendor's
   quota statuses and sentence as arguments. A status the vendor uses for
   something else — Tavily's 432, Linkup's missing 402 — is a [~quota] list,
   and a status with its own contracted sentence — DeepSeek's 408, a SearXNG
   instance without [format=json] — is a [~named] pair, checked before the auth
   row so a vendor can rename what 401 or 403 means on its own instance. *)
let check_status ~provider ?(quota = [ 402; 429 ]) ?(quota_message = "quota exhausted")
    ?(named = []) status =
  match List.assoc_opt status named with
  | Some failure -> Error failure
  | None ->
      if status = 401 || status = 403 then Error (auth_error ~provider)
      else if List.mem status quota then Error (quota_exhausted ~provider ~message:quota_message ())
      else if status >= 400 then Error (http_status_error ~provider status)
      else Ok ()

(* Which half of the result record carries prose: a search backend fills
   [snippet], a content backend fills [text] and leaves [snippet] empty,
   because filling both ships the same prose twice. *)
type record_body =
  | Snippet of { field : string; chars : int }
  | Content of { field : string; chars : int; snippet : (string * int) option }

let map_rows ~list_path ~url_field ~title_field ~body ?date ?score ~limit data =
  let rec walk keys json =
    match keys with [] -> json | key :: rest -> walk rest (Json.field key json)
  in
  let records = match Json.list (walk list_path data) with Some items -> items | None -> [] in
  let date_of item = match date with Some read -> read item | None -> None in
  let score_of item = match score with Some read -> read item | None -> None in
  List.filter_map
    (fun item ->
      match (Json.string_field url_field item, Json.string_field title_field item) with
      | Some url, Some title when url <> "" && title <> "" ->
          let snippet, text, text_truncated, uncapped_chars =
            match body with
            | Snippet { field; chars } ->
                let snippet, uncapped = truncate_snippet (Json.string_field field item) chars in
                (snippet, None, None, uncapped)
            | Content { field; chars; snippet } ->
                let text, truncated, uncapped =
                  truncate_text (Json.string_field field item) chars
                in
                let snippet =
                  match snippet with
                  | Some (field, chars) ->
                      fst (truncate_snippet (Json.string_field field item) chars)
                  | None -> None
                in
                (snippet, text, (if truncated then Some true else None), uncapped)
          in
          Some
            {
              result =
                {
                  Model.title;
                  url;
                  snippet;
                  text;
                  text_truncated;
                  published_date = date_of item;
                  score = score_of item;
                  image_url = None;
                  thumbnail_url = None;
                  width = None;
                  height = None;
                  source = None;
                };
              uncapped_chars;
            }
      | _ -> None)
    (take limit records)

let map_records ~list_path ~url_field ~title_field ~snippet_field ~snippet_chars ?date ?score ~limit
    data =
  map_rows ~list_path ~url_field ~title_field
    ~body:(Snippet { field = snippet_field; chars = snippet_chars })
    ?date ?score ~limit data

let map_content_records ~list_path ~url_field ~title_field ~content_field ~content_chars ?snippet
    ?date ?score ~limit data =
  map_rows ~list_path ~url_field ~title_field
    ~body:(Content { field = content_field; chars = content_chars; snippet })
    ?date ?score ~limit data

let map_image_records ~list_path ~image_url ?url ?title ?thumbnail_url ?dimensions ?source ?snippet
    ?date ?score ~limit data =
  let rec walk keys json =
    match keys with [] -> json | key :: rest -> walk rest (Json.field key json)
  in
  let records = match Json.list (walk list_path data) with Some items -> items | None -> [] in
  let positive = function Some n when n >= 1 -> Some n | _ -> None in
  List.filter_map
    (fun item ->
      match http_url (image_url item) with
      | None -> None
      | Some img_url ->
          let page_url =
            match Option.bind url (fun read -> http_url (read item)) with
            | Some u -> u
            | None -> img_url
          in
          let title =
            match Option.bind title (fun read -> read item) with
            | Some t ->
                let trimmed = String.trim t in
                if trimmed = "" then page_url else trimmed
            | None -> page_url
          in
          let thumbnail_url = Option.bind thumbnail_url (fun read -> http_url (read item)) in
          let width, height =
            match dimensions with
            | None -> (None, None)
            | Some read ->
                let w, h = read item in
                (positive w, positive h)
          in
          let source =
            match Option.bind source (fun read -> read item) with
            | Some s ->
                let trimmed = String.trim s in
                if trimmed = "" then None else Some trimmed
            | None -> None
          in
          let snippet, uncapped_chars =
            match snippet with
            | None -> (None, None)
            | Some (read, chars) -> truncate_snippet (read item) chars
          in
          Some
            {
              result =
                {
                  Model.title;
                  url = page_url;
                  snippet;
                  text = None;
                  text_truncated = None;
                  published_date = Option.bind date (fun read -> read item);
                  score = Option.bind score (fun read -> read item);
                  image_url = Some img_url;
                  thumbnail_url;
                  width;
                  height;
                  source;
                };
              uncapped_chars;
            })
    (take limit records)

(* One request through the grant, then status, decode, the optional payload
   check, and the outcome record. [parse] and [notice] read the decoded object
   because both depend on vendor shape: [notice] for the warnings an upstream
   sends with a successful body, [parse] for where the records sit.

   [~status] is the adapter's own {!check_status}, a partial application of this
   module's — the vendor's statuses and sentence are named once, beside the
   vendor, and an adapter with a paged walk (SearXNG) and one with a single call
   answer a status line the same way.

   [~decode] replaces {!decode_json_object} for the one vendor whose answer is
   not required to be an object; the default is the [malformed JSON response]
   row every other vendor gets. *)
let http_search ~provider ~(net : Net.t) ~request ~cost_for ~parse ~notice ?status ?check ?answer
    ?decode (q : search_query) =
  let ( let* ) = Result.bind in
  let on_status : int -> (unit, error) result =
    match status with Some read -> read | None -> fun status -> check_status ~provider status
  in
  match net.request request with
  | Error failure -> Error (transport_error ~provider failure)
  | Ok response ->
      let* () = on_status response.Caps.Authority.Net.status in
      let* data =
        (match decode with Some read -> read | None -> decode_json_object ~provider)
          response.Caps.Authority.Net.body
      in
      let* () = match check with Some read -> read data | None -> Ok () in
      let limit = q.Model.max_results in
      Ok
        {
          provider;
          results = parse data ~limit;
          answer = (match answer with Some read -> read data | None -> None);
          cost_usd = Some (cost_for limit);
          notice = notice q data;
        }

module type S = sig
  val name : string
  val supports_images : bool
  val search : search_query -> (outcome, error) result
  val aclose : unit -> unit
end

type t = (module S)

let name (module P : S) = P.name
let supports_images (module P : S) = P.supports_images

let search (module P : S) (q : search_query) =
  if q.Model.search_type = Model.Image && not P.supports_images then
    Error (unsupported_image_search ~provider:P.name)
  else P.search q

let aclose (module P : S) = P.aclose ()

type session = { adapter : t; warmup : unit -> bool }

let project_url = "https://github.com/scalefold/seekwright"
