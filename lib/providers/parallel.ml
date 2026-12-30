module Civil = Seekwright_time.Civil

module Model = Seekwright.Model
module Provider = Seekwright.Provider
module Mcp = Mcp_client

let ( let* ) = Result.bind

let name = "parallel"

let endpoint = Uri.of_string "https://api.parallel.ai/v1/search"

let images_endpoint = Uri.of_string "https://api.parallel.ai/v1/images/search"

let mcp_uri = Uri.of_string "https://mcp.parallel.ai/mcp"

(* Coarse freshness to day count: Day (1), Week (7), Month (30), Year (365). *)
let recency_days = function
  | Model.Day -> 1
  | Model.Week -> 7
  | Model.Month -> 30
  | Model.Year -> 365

let after_date ~(now : unit -> float) period =
  Civil.date_of_days
    (Civil.days_of_secs
       (Civil.whole_seconds (now () -. float_of_int (recency_days period * 86400))))

(* Shared result parser for both REST and MCP payloads. *)
let parse_results data ~limit ~text_chars =
  let items =
    match data with
    | `Assoc _ -> ( match Provider.Json.field "results" data with `List items -> items | _ -> [])
    | _ -> []
    (* a JSON array or scalar is not a result set *)
  in
  List.filter_map
    (fun item ->
      match Provider.Json.string_field "url" item with
      | None | Some "" -> None
      | Some url ->
          (* [excerpts] is a list of strings; anything else in it is not
             prose and is skipped. *)
          let excerpts =
            match Provider.Json.field "excerpts" item with
            | `List parts ->
                List.filter_map
                  (fun part ->
                    match part with `String text when text <> "" -> Some text | _ -> None)
                  parts
            | _ -> []
          in
          let clipped, truncated, uncapped_chars =
            Provider.truncate_text (Some (String.concat "\n\n" excerpts)) text_chars
          in
          (* A result with no title is still citable by URL, so the URL stands
             in for the title rather than the record being dropped. *)
          let title =
            match Provider.Json.string_field "title" item with
            | Some title when title <> "" -> title
            | _ -> url
          in
          Some
            {
              Provider.result =
                {
                  Model.title;
                  url;
                  snippet = None;
                  text = clipped;
                  text_truncated = (if truncated then Some true else None);
                  published_date = Provider.Json.string_field "publish_date" item;
                  score = None;
                  image_url = None;
                  thumbnail_url = None;
                  width = None;
                  height = None;
                  source = None;
                };
              uncapped_chars;
            })
    (Provider.take limit items)

let dimensions_of item =
  let top =
    (Provider.Json.positive_int_field "width" item, Provider.Json.positive_int_field "height" item)
  in
  match top with
  | (Some _ as w), (Some _ as h) -> (w, h)
  | _ -> (
      let dims = Provider.Json.field "dimensions" item in
      let nested =
        ( Provider.Json.positive_int_field "width" dims,
          Provider.Json.positive_int_field "height" dims )
      in
      match nested with
      | (Some _ as w), (Some _ as h) -> (w, h)
      | _ -> ( match top with Some _, _ | _, Some _ -> top | None, None -> nested))

let parse_image_results data ~limit =
  Provider.map_image_records ~list_path:[ "results" ]
    ~image_url:(Provider.Json.string_field "image_url")
    ~url:(fun item ->
      match Provider.http_url (Provider.Json.string_field "source_page_url" item) with
      | Some _ as u -> u
      | None -> Provider.Json.string_field "url" item)
    ~title:(Provider.Json.string_field "title")
    ~thumbnail_url:(Provider.Json.string_field "thumbnail_url")
    ~dimensions:dimensions_of
    ~source:(Provider.Json.string_field "source")
    ~limit data

(* Upstream defaults to [advanced] ($5/1k) if [mode] is omitted, so always send an explicit mode. *)
let image_mode mode = if mode = "advanced" then "advanced" else "fast"

let image_request_body ~(mode : string) (q : Provider.search_query) =
  let source_policy =
    let s = [] in
    let s =
      if q.Model.include_domains <> [] then
        ("include_domains", `List (List.map (fun d -> `String d) q.Model.include_domains)) :: s
      else s
    in
    if q.Model.exclude_domains <> [] then
      ("exclude_domains", `List (List.map (fun d -> `String d) q.Model.exclude_domains)) :: s
    else s
  in
  let fields =
    [
      ("search_queries", `List [ `String q.Model.query ]);
      ("mode", `String (image_mode mode));
      ("max_results", `Int q.Model.max_results);
    ]
  in
  let fields =
    if source_policy <> [] then fields @ [ ("source_policy", `Assoc source_policy) ] else fields
  in
  `Assoc fields

(* Request body with advanced_settings for domain, date, and location filters. *)
let request_body ~(mode : string) ~(now : unit -> float) (q : Provider.search_query) =
  let source_policy =
    let s = [] in
    let s =
      if q.Model.include_domains <> [] then
        ("include_domains", `List (List.map (fun d -> `String d) q.Model.include_domains)) :: s
      else s
    in
    let s =
      if q.Model.exclude_domains <> [] then
        ("exclude_domains", `List (List.map (fun d -> `String d) q.Model.exclude_domains)) :: s
      else s
    in
    match q.Model.recency with
    | Some period -> ("after_date", `String (after_date ~now period)) :: s
    | None -> s
  in
  let advanced =
    let a = [ ("max_results", `Int q.Model.max_results) ] in
    let a = if source_policy <> [] then ("source_policy", `Assoc source_policy) :: a else a in
    match q.Model.country with Some country -> ("location", `String country) :: a | None -> a
  in
  `Assoc
    [
      ("search_queries", `List [ `String q.Model.query ]);
      ("mode", `String mode);
      ("advanced_settings", `Assoc advanced);
    ]

let upstream_warnings data =
  let warnings = match data with `Assoc _ -> Provider.Json.field "warnings" data | _ -> `Null in
  match warnings with
  | `List entries ->
      let messages =
        List.filter_map (fun entry -> Provider.Json.string_field "message" entry) entries
      in
      if messages <> [] then Some ("upstream warnings: " ^ String.concat "; " messages) else None
  | _ -> None

(* Three clauses, one owner for every sentence. The language, safe-search and
   exclude_domains buckets all come from the shared constraint report's wording:
   this adapter sends domains, dates and location, so those are the buckets left
   to name. Parallel names each dropped bucket in its own clause rather than one
   joined sentence, so the report is asked three times, once with each bucket
   left unanswered — one of them the vendor's own rule, that upstream drops
   [exclude_domains] when [include_domains] is set. The warnings ride a
   successful body, so only the payload can report them. *)
let compose_notices (q : Provider.search_query) data =
  let parts =
    let p = [] in
    let p =
      match
        Provider.ignored_constraints q ~domains:true ~dates:true ~geo:true ~language:(Some true)
          ~safety:true ~drops_exclude_domains:true
      with
      | Some report -> report :: p
      | None -> p
    in
    let p =
      match
        Provider.ignored_constraints q ~domains:true ~dates:true ~geo:true ~language:(Some false)
          ~safety:true ~drops_exclude_domains:false
      with
      | Some report -> report :: p
      | None -> p
    in
    let p =
      match
        Provider.ignored_constraints q ~domains:true ~dates:true ~geo:true ~language:(Some true)
          ~safety:false ~drops_exclude_domains:false
      with
      | Some report -> report :: p
      | None -> p
    in
    let p = match upstream_warnings data with Some w -> w :: p | None -> p in
    List.rev p
  in
  if parts = [] then None else Some (String.concat "; " parts)

let compose_image_notices ~(mode : string) (q : Provider.search_query) data =
  let parts =
    let p = [] in
    let p =
      match
        Provider.ignored_constraints q ~domains:true ~dates:false ~geo:false ~language:(Some false)
          ~safety:false ~drops_exclude_domains:true
      with
      | Some report -> report :: p
      | None -> p
    in
    let p = match upstream_warnings data with Some w -> w :: p | None -> p in
    let p =
      if mode <> "fast" && mode <> "advanced" then "parallel image search ran in fast mode" :: p
      else p
    in
    List.rev p
  in
  if parts = [] then None else Some (String.concat "; " parts)

let check_status =
  Provider.check_status ~provider:name ~quota_message:"rate limited or out of credits"

let decode_json body =
  match Yojson.Safe.from_string body with
  | exception Yojson.Json_error _ ->
      Error (Provider.provider_error ~provider:name "malformed JSON response")
  | data -> Ok data

let make ~cost_for ?image_cost_for ?(text_chars = 2000) ?(mode = "fast") ~key ~now ~net () =
  let image_cost_for = Option.value ~default:cost_for image_cost_for in
  let adapter =
    (module struct
      let name = name
      let supports_images = true

      (* This half keeps its own decode: a body that is valid JSON but not an
         object answers with an empty result set here — [parse_results] is shared
         with the MCP half and reads "this is not a result set" — where the shared
         {!Seekwright.Provider.decode_json_object} would report the [malformed
         JSON response] row. The contract suite's [non_object_is_empty] carve-out
         is that vendor fact; everything else in the tail is the shared one. *)
      let search (q : Provider.search_query) =
        let uri, body, cost, parse, notice =
          match q.Model.search_type with
          | Model.Web ->
              ( endpoint,
                request_body ~mode ~now q,
                cost_for,
                (fun data ~limit -> parse_results data ~limit ~text_chars),
                compose_notices )
          | Model.Image ->
              ( images_endpoint,
                image_request_body ~mode q,
                image_cost_for,
                parse_image_results,
                compose_image_notices ~mode )
        in
        Provider.http_search ~provider:name ~net ~cost_for:cost ~status:check_status
          ~request:
            {
              meth = `POST;
              uri;
              headers = [ ("x-api-key", key); ("Content-Type", "application/json") ];
              body = Some (Yojson.Safe.to_string body);
            }
          ~decode:decode_json ~parse ~notice q

      let aclose () = ()
    end : Provider.S)
  in
  adapter

let mcp_tool = "web_search"
let mcp_image_tool = "image_search"

let mcp_arguments (q : Provider.search_query) =
  `Assoc
    [ ("objective", `String q.Model.query); ("search_queries", `List [ `String q.Model.query ]) ]

let mcp_image_arguments (q : Provider.search_query) =
  `Assoc
    [
      ("objective", `String q.Model.query);
      ("search_queries", `List [ `String q.Model.query ]);
      ("mode", `String "fast");
    ]

let has_results_list = function
  | `Assoc fields -> (
      match List.assoc_opt "results" fields with Some (`List _) -> true | _ -> false)
  | _ -> false

let decode_mcp_json text =
  match Yojson.Safe.from_string text with
  | exception Yojson.Json_error _ -> None
  | data -> Some data

let decode_mcp_answer (answer : Mcp.tool_result) =
  match (answer.Mcp.structured_content, decode_mcp_json answer.Mcp.text) with
  | Some structured, Some text_data ->
      if has_results_list structured || not (has_results_list text_data) then Some structured
      else Some text_data
  | Some structured, None -> Some structured
  | None, text_data -> text_data

let make_mcp ~cost_for ?(text_chars = 2000) ~name ~uri ~net () =
  let client = Mcp.create ~provider:name ~net ~uri () in
  let adapter =
    (module struct
      let name = name
      let supports_images = true

      let search (q : Provider.search_query) =
        let tool_name, arguments =
          match q.Model.search_type with
          | Model.Web -> (mcp_tool, mcp_arguments q)
          | Model.Image -> (mcp_image_tool, mcp_image_arguments q)
        in
        let* answer = Mcp.call_tool client ~name:tool_name ~arguments in
        match decode_mcp_answer answer with
        | None -> Error (Provider.provider_error ~provider:name "malformed JSON response")
        | Some data ->
            let results, notice =
              let base_notice =
                Provider.ignored_constraints q ~domains:false ~dates:false ~geo:false ~language:None
                  ~safety:false ~drops_exclude_domains:false
              in
              match q.Model.search_type with
              | Model.Web -> (parse_results data ~limit:q.Model.max_results ~text_chars, base_notice)
              | Model.Image ->
                  let notice =
                    match (base_notice, upstream_warnings data) with
                    | None, None -> None
                    | Some n, None | None, Some n -> Some n
                    | Some a, Some b -> Some (a ^ "; " ^ b)
                  in
                  (parse_image_results data ~limit:q.Model.max_results, notice)
            in
            Ok
              {
                Provider.provider = name;
                results;
                answer = None;
                cost_usd = Some (cost_for q.Model.max_results);
                notice;
              }

      let aclose () = Mcp.aclose client
    end : Provider.S)
  in
  { Provider.adapter; Provider.warmup = (fun () -> Result.is_ok (Mcp.connect client)) }
