module Caps = Mcp_caps
module Model = Seekwright.Model
module Provider = Seekwright.Provider

let name = "scrappa"

let endpoint = Uri.of_string "https://scrappa.co/api/search-light"
let images_endpoint = Uri.of_string "https://scrappa.co/api/images"

(* Documented ceiling: max 20 results. *)
let max_num = 20

let num_of max_results = min max_results max_num

let date_restrict_of = function
  | Model.Day -> "d1"
  | Model.Week -> "w1"
  | Model.Month -> "m1"
  | Model.Year -> "y1"

let request_uri (q : Provider.search_query) =
  let params =
    [
      ("query", [ Provider.site_filtered_query q ]);
      ("num", [ string_of_int (num_of q.Model.max_results) ]);
    ]
  in
  let params =
    match q.Model.country with Some code -> params @ [ ("gl", [ code ]) ] | None -> params
  in
  let params =
    match q.Model.language with
    | Some code -> params @ [ ("hl", [ String.lowercase_ascii code ]) ]
    | None -> params
  in
  let params =
    match q.Model.recency with
    | Some period -> params @ [ ("dateRestrict", [ date_restrict_of period ]) ]
    | None -> params
  in
  let params =
    match q.Model.safe_search with
    | Some true -> params @ [ ("safe", [ "active" ]) ]
    | Some false -> params @ [ ("safe", [ "off" ]) ]
    | None -> params
  in
  Uri.with_query endpoint params

let image_request_uri (q : Provider.search_query) =
  (* Conservative: only send verified query and num parameters on [/api/images]. *)
  Uri.with_query images_endpoint
    [
      ("query", [ Provider.site_filtered_query q ]);
      ("num", [ string_of_int (num_of q.Model.max_results) ]);
    ]

let parse ~snippet_chars data ~limit =
  Provider.map_records ~list_path:[ "organic_results" ] ~url_field:"link" ~title_field:"title"
    ~snippet_field:"snippet" ~snippet_chars ~limit data

let parse_images data ~limit =
  Provider.map_image_records ~list_path:[ "data"; "results" ]
    ~image_url:(Provider.Json.string_field "image_url")
    ~url:(Provider.Json.string_field "source_url")
    ~title:(Provider.Json.string_field "title")
    ~thumbnail_url:(Provider.Json.string_field "thumbnail_url")
    ~dimensions:(fun item ->
      (Provider.Json.positive_int_field "width" item, Provider.Json.positive_int_field "height" item))
    ~source:(Provider.Json.string_field "domain")
    ~limit data

(* 402 is credit exhaustion; 429 is rate limit. *)
let check_status =
  Provider.check_status ~provider:name ~quota_message:"rate limited or out of credits"

let search ~cost_for ~snippet_chars ~key (net : Provider.Net.t) (q : Provider.search_query) =
  let uri, parse_fn, notice =
    match q.Model.search_type with
    | Model.Web ->
        ( request_uri q,
          parse ~snippet_chars,
          fun q _data ->
            Provider.ignored_constraints q ~domains:true ~dates:true ~geo:true ~language:(Some true)
              ~safety:true ~drops_exclude_domains:false )
    | Model.Image ->
        ( image_request_uri q,
          parse_images,
          fun q _data ->
            Provider.ignored_constraints q ~domains:true ~dates:false ~geo:false ~language:None
              ~safety:false ~drops_exclude_domains:false )
  in
  Provider.http_search ~provider:name ~net ~status:check_status
    ~request:{ Caps.Authority.Net.meth = `GET; uri; headers = [ ("x-api-key", key) ]; body = None }
    ~cost_for ~parse:parse_fn ~notice q

let make ~cost_for ?(snippet_chars = 500) ~key ~net () : Provider.t =
  (module struct
    let name = name
    let supports_images = true
    let search = search ~cost_for ~snippet_chars ~key net

    (* Shared network grant; must not be closed by adapter instance. *)
    let aclose () = ()
  end : Provider.S)
