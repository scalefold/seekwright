module Caps = Mcp_caps
module Model = Seekwright.Model
module Provider = Seekwright.Provider

let name = "serper"

let endpoint = Uri.of_string "https://google.serper.dev/search"
let images_endpoint = Uri.of_string "https://google.serper.dev/images"

let tbs_of = function
  | Model.Day -> "qdr:d"
  | Model.Week -> "qdr:w"
  | Model.Month -> "qdr:m"
  | Model.Year -> "qdr:y"

let request_body (q : Provider.search_query) =
  let fields =
    [ ("q", `String (Provider.site_filtered_query q)); ("num", `Int q.Model.max_results) ]
  in
  let fields =
    match q.Model.country with Some code -> fields @ [ ("gl", `String code) ] | None -> fields
  in
  let fields =
    match q.Model.language with
    | Some code -> fields @ [ ("hl", `String (String.lowercase_ascii code)) ]
    | None -> fields
  in
  let fields =
    match q.Model.recency with
    | Some period -> fields @ [ ("tbs", `String (tbs_of period)) ]
    | None -> fields
  in
  Yojson.Safe.to_string (`Assoc fields)

let parse ~snippet_chars data ~limit =
  Provider.map_records ~list_path:[ "organic" ] ~url_field:"link" ~title_field:"title"
    ~snippet_field:"snippet" ~snippet_chars
    ~date:(Provider.Json.string_field "date")
    ~limit data

let non_empty_string_field key item =
  match Provider.Json.string_field key item with
  | Some s ->
      let trimmed = String.trim s in
      if trimmed = "" then None else Some trimmed
  | None -> None

let parse_images data ~limit =
  Provider.map_image_records ~list_path:[ "images" ]
    ~image_url:(Provider.Json.string_field "imageUrl")
    ~url:(Provider.Json.string_field "link")
    ~title:(Provider.Json.string_field "title")
    ~thumbnail_url:(Provider.Json.string_field "thumbnailUrl")
    ~dimensions:(fun item ->
      ( Provider.Json.positive_int_field "imageWidth" item,
        Provider.Json.positive_int_field "imageHeight" item ))
    ~source:(fun item ->
      match non_empty_string_field "source" item with
      | Some _ as s -> s
      | None -> non_empty_string_field "domain" item)
    ~limit data

(* 402/429 indicates credit exhaustion or rate limit. *)
let check_status =
  Provider.check_status ~provider:name ~quota_message:"rate limited or out of credits"

let search ~cost_for ~snippet_chars ~key (net : Provider.Net.t) (q : Provider.search_query) =
  let uri, parse_fn =
    match q.Model.search_type with
    | Model.Web -> (endpoint, parse ~snippet_chars)
    | Model.Image -> (images_endpoint, parse_images)
  in
  Provider.http_search ~provider:name ~net ~status:check_status
    ~request:
      {
        Caps.Authority.Net.meth = `POST;
        uri;
        headers = [ ("X-API-KEY", key); ("Content-Type", "application/json") ];
        body = Some (request_body q);
      }
    ~cost_for ~parse:parse_fn
    ~notice:(fun q _data ->
      Provider.ignored_constraints q ~domains:true ~dates:true ~geo:true ~language:None
        ~safety:false ~drops_exclude_domains:false)
    q

let make ~cost_for ?(snippet_chars = 500) ~key ~net () : Provider.t =
  (module struct
    let name = name
    let supports_images = true
    let search = search ~cost_for ~snippet_chars ~key net

    (* Shared network grant; must not be closed by adapter instance. *)
    let aclose () = ()
  end : Provider.S)
