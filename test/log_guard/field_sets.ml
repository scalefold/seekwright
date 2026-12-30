(* The two decision lines an operator aggregates on must keep a fixed
   shape whatever the content setting is.

   [search.ok] and [fetch.ok] are the counts-and-flags events. Content rides
   separate events ([search.result], [search.answer], [fetch.content]) behind
   [logging.log_content], so this suite pins both halves of that rule:

   - the key set of the decision line, exactly, in both settings;
   - every sentinel the caller supplied (query text, URL/path, title, snippet
     and page body) is absent from the decision line in both settings — and,
     with content logging on, present in the content event that owns it, which
     is what makes the absence a real assertion rather than a typo in a string.

   The engines are the real ones over a stub provider and a stub fetcher, the
   position [httpx.MockTransport] holds in the Python suites: no socket, no key,
   no provider contact. *)

module Caps = Mcp_caps
module Config = Seekwright.Config
module Engine = Seekwright.Engine
module Model = Seekwright.Model
module Provider = Seekwright.Provider
module Safety = Seekwright.Safety
module A = Alcotest
open Test_support

let clock () = 1768478400.
let now () = 1768478400.

(* Every value a caller supplied that must never reach an ordinary log line. *)
let query_sentinel = "SENTINEL_QUERY_TEXT"
let title_sentinel = "SENTINEL_TITLE"
let url_sentinel = "SENTINEL_URL"
let path_sentinel = "SENTINEL_PATH"
let snippet_sentinel = "SENTINEL_SNIPPET"
let body_sentinel = "SENTINEL_BODY"
let answer_sentinel = "SENTINEL_ANSWER"
let image_url_sentinel = "SENTINEL_IMAGE_URL"
let thumbnail_url_sentinel = "SENTINEL_THUMBNAIL_URL"
let source_sentinel = "SENTINEL_SOURCE"

let sentinels =
  [
    query_sentinel;
    title_sentinel;
    url_sentinel;
    path_sentinel;
    snippet_sentinel;
    body_sentinel;
    answer_sentinel;
    image_url_sentinel;
    thumbnail_url_sentinel;
    source_sentinel;
  ]

type captured = { level : Config.log_level; event : string; fields : (string * Yojson.Safe.t) list }

let sink lines : Engine.log = fun level event fields -> lines := { level; event; fields } :: !lines

let events lines name = List.filter (fun (line : captured) -> line.event = name) lines

let only lines name =
  match events lines name with
  | [ line ] -> line
  | many -> A.failf "expected exactly one %s event, got %d" name (List.length many)

let keys (line : captured) = List.map fst line.fields |> List.sort String.compare

let rendered (line : captured) = Yojson.Safe.to_string (`Assoc line.fields)

let check_absent label text =
  List.iter
    (fun sentinel ->
      A.(check bool)
        (Printf.sprintf "%s omits %s" label sentinel)
        false
        (contains ~haystack:text ~needle:sentinel))
    sentinels

let check_present label text sentinel =
  A.(check bool)
    (Printf.sprintf "%s carries %s" label sentinel)
    true
    (contains ~haystack:text ~needle:sentinel)

let search_config ~log_content =
  let providers = [ ("exa", { Config.default_provider_config with Config.enabled = true }) ] in
  match
    Config.resolve ~providers ~logging:{ Config.default_logging_config with Config.log_content } ()
  with
  | Ok config -> config
  | Error message -> A.failf "the search fixture config was refused: %s" message

let hit ?snippet ?text ?image_url ?thumbnail_url ?width ?height ?source title url : Provider.hit =
  {
    Provider.result =
      {
        Model.title;
        url;
        snippet;
        text;
        text_truncated = None;
        published_date = None;
        score = None;
        image_url;
        thumbnail_url;
        width;
        height;
        source;
      };
    uncapped_chars = None;
  }

let search_provider () : Provider.t =
  (module struct
    let name = "exa"
    let supports_images = false

    let search _query =
      Ok
        {
          Provider.provider = name;
          results =
            [
              hit ~snippet:snippet_sentinel
                ~image_url:("https://cdn.example.test/" ^ image_url_sentinel)
                ~thumbnail_url:("https://thumb.example.test/" ^ thumbnail_url_sentinel)
                ~width:800 ~height:600 ~source:source_sentinel title_sentinel
                ("https://example.test/" ^ url_sentinel);
              hit ~text:body_sentinel ("Second " ^ title_sentinel) "https://example.test/second";
            ];
          answer = Some answer_sentinel;
          cost_usd = Some 0.0;
          notice = None;
        }

    let aclose () = ()
  end : Provider.S)

let query text : Model.search_query =
  {
    Model.query = text;
    search_type = Model.Web;
    max_results = 5;
    include_domains = [];
    exclude_domains = [];
    country = None;
    language = None;
    recency = None;
    safe_search = None;
  }

let search_events ~log_content =
  let lines = ref [] in
  let config = search_config ~log_content in
  let engine =
    Engine.Search.create config ~log:(sink lines) [ ("exa", search_provider ()) ] ~clock ~now ()
  in
  (match Engine.Search.search engine ~provider:"exa" (query query_sentinel) with
  | Ok _ -> ()
  | Error _ -> A.fail "the stub search failed");
  !lines

let search_ok_keys =
  [
    "answer";
    "cost_usd";
    "fell_back";
    "max_results";
    "mode";
    "ms";
    "notice";
    "provider";
    "qhash";
    "qlen";
    "results";
    "sanitized";
    "search_type";
  ]

let test_search_ok_field_set_with_content_off () =
  let lines = search_events ~log_content:false in
  let ok = only lines "search.ok" in
  A.(check string) "search.ok stays at INFO" "INFO" (Config.show_log_level ok.level);
  A.(check (list string)) "search.ok has exactly its fixed fields" search_ok_keys (keys ok);
  A.(check int)
    "no content event is emitted when the setting is off" 0
    (List.length (events lines "search.result") + List.length (events lines "search.answer"));
  check_absent "search.ok" (rendered ok)

let test_search_ok_field_set_with_content_on () =
  let lines = search_events ~log_content:true in
  let ok = only lines "search.ok" in
  A.(check (list string)) "search.ok keeps the same fixed fields" search_ok_keys (keys ok);
  check_absent "search.ok" (rendered ok);
  (* The other half of the assertion: the sentinels exist, and the content
     events — not the decision line — are where they go. *)
  let content =
    String.concat "\n"
      (List.map rendered (events lines "search.result" @ events lines "search.answer"))
  in
  check_present "search.result" content title_sentinel;
  check_present "search.result" content url_sentinel;
  check_present "search.result" content snippet_sentinel;
  check_present "search.result" content body_sentinel;
  check_present "search.result" content image_url_sentinel;
  check_present "search.result" content thumbnail_url_sentinel;
  check_present "search.result" content source_sentinel;
  check_present "search.answer" content answer_sentinel

let fetch_config ~log_content =
  match
    Config.resolve
      ~fetch:{ Config.default_fetch_config with Config.enabled = true }
      ~logging:{ Config.default_logging_config with Config.log_content }
      ()
  with
  | Ok config -> config
  | Error message -> A.failf "the fetch fixture config was refused: %s" message

let body = body_sentinel ^ " " ^ String.make 260 'x'

let fetch_fixture : Engine.Fetch.fetcher =
  {
    Engine.Fetch.name = "http";
    cost_usd = None;
    fetch =
      (fun ~url ~offset:_ ~max_chars:_ ->
        Ok
          {
            Engine.Fetch.url;
            title = Some title_sentinel;
            text = body;
            content_type = Some "text/html";
            status_code = 200;
            truncated = false;
            total_chars = String.length body;
            path_addressable = false;
            image = None;
          });
    aclose = (fun () -> ());
  }

let readers : Engine.Fetch.Readers.t =
  {
    Engine.Fetch.Readers.parse_path = (fun _ -> Ok ());
    render_schema = (fun _ -> None);
    select_paths = (fun ~text:_ ~path:_ ~max_chars:_ -> ([], 0));
    select_passages = (fun ~text:_ ~query:_ ~max_chars:_ -> ([], 0));
  }

let fetch_url =
  "https://example.test/" ^ url_sentinel ^ "/" ^ path_sentinel ^ "?token=" ^ query_sentinel

let fetch_events ~log_content =
  let lines = ref [] in
  let config = fetch_config ~log_content in
  let engine =
    match Engine.Fetch.create config fetch_fixture ~readers ~log:(sink lines) ~clock ~now () with
    | Ok engine -> engine
    | Error message -> A.failf "the fetch engine refused the fixture: %s" message
  in
  (match Engine.Fetch.fetch engine ~structure:false fetch_url with
  | Ok _ -> ()
  | Error (Engine.Fetch.Refused message) -> A.failf "the fixture fetch was refused: %s" message
  | Error (Engine.Fetch.Blocked message) -> A.failf "the fixture fetch was blocked: %s" message
  | Error (Engine.Fetch.Failed message) -> A.failf "the fixture fetch failed: %s" message);
  !lines

let fetch_ok_keys =
  [ "cached"; "chars"; "fell_back"; "host"; "ms"; "sanitized"; "status"; "truncated" ]

let test_fetch_ok_field_set_with_content_off () =
  let lines = fetch_events ~log_content:false in
  let ok = only lines "fetch.ok" in
  A.(check (list string)) "fetch.ok has exactly its fixed fields" fetch_ok_keys (keys ok);
  A.(check int)
    "no content event is emitted when the setting is off" 0
    (List.length (events lines "fetch.content"));
  check_absent "fetch.ok" (rendered ok)

let test_fetch_ok_field_set_with_content_on () =
  let lines = fetch_events ~log_content:true in
  let ok = only lines "fetch.ok" in
  A.(check (list string)) "fetch.ok keeps the same fixed fields" fetch_ok_keys (keys ok);
  check_absent "fetch.ok" (rendered ok);
  let content = String.concat "\n" (List.map rendered (events lines "fetch.content")) in
  check_present "fetch.content" content title_sentinel;
  check_present "fetch.content" content body_sentinel

let flagged_sentinel = "SENTINEL_FLAGGED_INJECTION_PAYLOAD"
let clean_sentinel = "SENTINEL_CLEAN_SURVIVING_PAYLOAD"

let safety_config_for ~default_mode =
  {
    Config.default_safety_config with
    enabled = true;
    default_mode;
    endpoint = Some "http://safety.test:8081";
    warn_threshold = 0.50;
    block_threshold = 0.85;
  }

let stub_safety_net () : Provider.Net.t =
  {
    Provider.Net.request =
      (fun (req : Caps.Authority.Net.request) ->
        let body = Option.value ~default:"{}" req.body in
        let items =
          match Yojson.Safe.from_string body with
          | `Assoc fields -> (
              match List.assoc_opt "items" fields with Some (`List xs) -> xs | _ -> [])
          | _ -> []
        in
        let results =
          List.filter_map
            (function
              | `Assoc fields -> (
                  match (List.assoc_opt "id" fields, List.assoc_opt "text" fields) with
                  | Some (`String id), Some (`String text) ->
                      let score =
                        if contains ~haystack:text ~needle:flagged_sentinel then 0.96 else 0.05
                      in
                      Some
                        (`Assoc
                           [
                             ("id", `String id);
                             ("score", `Float score);
                             ("label", `String (if score >= 0.85 then "unsafe" else "safe"));
                           ])
                  | _ -> None)
              | _ -> None)
            items
        in
        Ok
          {
            Caps.Authority.Net.status = 200;
            headers = [ ("content-type", "application/json") ];
            body = Yojson.Safe.to_string (`Assoc [ ("results", `List results) ]);
          });
  }

let all_logs_text lines =
  String.concat "\n" (List.map (fun line -> line.event ^ ":" ^ rendered line) lines)

let test_safety_search_no_leak_with_content_on () =
  let make_provider () : Provider.t =
    (module struct
      let name = "exa"
      let supports_images = false

      let search _query =
        Ok
          {
            Provider.provider = name;
            results =
              [
                hit ~snippet:clean_sentinel "Clean Title" "https://example.test/clean";
                hit ~snippet:flagged_sentinel ("Bad " ^ flagged_sentinel)
                  "https://example.test/flagged";
              ];
            answer = Some ("Answer with " ^ flagged_sentinel);
            cost_usd = Some 0.002;
            notice = None;
          }

      let aclose () = ()
    end : Provider.S)
  in
  let run_case mode =
    let lines = ref [] in
    let scfg = safety_config_for ~default_mode:mode in
    let cfg =
      match
        Config.resolve
          ~providers:[ ("exa", { Config.default_provider_config with enabled = true }) ]
          ~logging:{ Config.default_logging_config with log_content = true }
          ~safety:scfg ()
      with
      | Ok c -> c
      | Error msg -> A.failf "config: %s" msg
    in
    let screener = Safety.create scfg ~net:(stub_safety_net ()) ~log:(sink lines) ~clock () in
    let engine =
      Engine.Search.create cfg ~safety:screener ~log:(sink lines)
        [ ("exa", make_provider ()) ]
        ~clock ~now ()
    in
    let res = Engine.Search.search engine ~provider:"exa" (query "safety test") in
    (res, !lines)
  in
  (* Quarantine: surviving clean item logged; flagged item & answer absent everywhere. *)
  let q_res, q_lines = run_case Config.Safety_quarantine in
  let resp = match q_res with Ok r -> r | Error _ -> A.fail "quarantine search should succeed" in
  let ok = only q_lines "search.ok" in
  A.(check (list string)) "search.ok keys unchanged under quarantine" search_ok_keys (keys ok);
  A.(check bool)
    "flagged sentinel absent from notice" false
    (contains ~haystack:(Option.value ~default:"" resp.Model.notice) ~needle:flagged_sentinel);
  A.(check bool)
    "flagged sentinel absent from all logs (even log_content=true)" false
    (contains ~haystack:(all_logs_text q_lines) ~needle:flagged_sentinel);
  A.(check int)
    "quarantined search.answer not logged" 0
    (List.length (events q_lines "search.answer"));
  let content = String.concat "\n" (List.map rendered (events q_lines "search.result")) in
  check_present "surviving search.result" content clean_sentinel;
  (* Block: short-circuits before search.ok / search.result / search.answer; no sentinel anywhere. *)
  let b_res, b_lines = run_case Config.Safety_block in
  let err_msg =
    match b_res with Error (Engine.Search.Blocked m) -> m | _ -> A.fail "expected search Blocked"
  in
  A.(check bool)
    "flagged sentinel absent from blocked error" false
    (contains ~haystack:err_msg ~needle:flagged_sentinel);
  A.(check int) "no search.ok on block" 0 (List.length (events b_lines "search.ok"));
  A.(check int) "no search.result on block" 0 (List.length (events b_lines "search.result"));
  A.(check int) "no search.answer on block" 0 (List.length (events b_lines "search.answer"));
  A.(check bool)
    "flagged sentinel absent from all block logs" false
    (contains ~haystack:(all_logs_text b_lines) ~needle:flagged_sentinel)

let test_safety_fetch_no_leak_with_content_on () =
  let run_case ~mode ~title ~text =
    let lines = ref [] in
    let scfg = safety_config_for ~default_mode:mode in
    let cfg =
      match
        Config.resolve
          ~fetch:{ Config.default_fetch_config with enabled = true }
          ~logging:{ Config.default_logging_config with log_content = true }
          ~safety:scfg ()
      with
      | Ok c -> c
      | Error msg -> A.failf "config: %s" msg
    in
    let fetcher : Engine.Fetch.fetcher =
      {
        name = "http";
        cost_usd = None;
        fetch =
          (fun ~url ~offset:_ ~max_chars:_ ->
            Ok
              {
                Engine.Fetch.url;
                title;
                text;
                content_type = Some "text/html";
                status_code = 200;
                truncated = false;
                total_chars = String.length text;
                path_addressable = false;
                image = None;
              });
        aclose = (fun () -> ());
      }
    in
    let screener = Safety.create scfg ~net:(stub_safety_net ()) ~log:(sink lines) ~clock () in
    let engine =
      match
        Engine.Fetch.create cfg fetcher ~readers ~safety:screener ~log:(sink lines) ~clock ~now ()
      with
      | Ok e -> e
      | Error msg -> A.failf "fetch create: %s" msg
    in
    let res = Engine.Fetch.fetch engine "https://example.test/page" in
    (res, !lines)
  in
  let flagged_body = flagged_sentinel ^ " " ^ String.make 240 'x' in
  (* Whole page quarantined: fetch.ok key set unchanged, fetch.content skipped, no sentinel anywhere. *)
  let q_res, q_lines =
    run_case ~mode:Config.Safety_quarantine
      ~title:(Some ("Bad " ^ flagged_sentinel))
      ~text:flagged_body
  in
  let q_page = match q_res with Ok r -> r | Error _ -> A.fail "quarantine fetch should succeed" in
  let ok = only q_lines "fetch.ok" in
  A.(check (list string)) "fetch.ok keys unchanged under quarantine" fetch_ok_keys (keys ok);
  A.(check int)
    "fetch.content skipped when whole page quarantined" 0
    (List.length (events q_lines "fetch.content"));
  A.(check bool)
    "flagged sentinel absent from fetch notice" false
    (contains ~haystack:(Option.value ~default:"" q_page.Model.notice) ~needle:flagged_sentinel);
  A.(check bool)
    "flagged sentinel absent from all fetch quarantine logs" false
    (contains ~haystack:(all_logs_text q_lines) ~needle:flagged_sentinel);
  (* Title quarantined, body clean: surviving body logged, flagged title never logged. *)
  let clean_body = clean_sentinel ^ " " ^ String.make 240 'x' in
  let t_res, t_lines =
    run_case ~mode:Config.Safety_quarantine
      ~title:(Some ("Bad " ^ flagged_sentinel))
      ~text:clean_body
  in
  ignore (match t_res with Ok r -> r | Error _ -> A.fail "title-quarantine fetch should succeed");
  let t_content = String.concat "\n" (List.map rendered (events t_lines "fetch.content")) in
  check_present "surviving fetch.content" t_content clean_sentinel;
  A.(check bool)
    "flagged title absent from all logs" false
    (contains ~haystack:(all_logs_text t_lines) ~needle:flagged_sentinel);
  (* Block: short-circuits before fetch.ok / fetch.content; no sentinel anywhere. *)
  let b_res, b_lines =
    run_case ~mode:Config.Safety_block ~title:(Some "Title") ~text:flagged_body
  in
  let err_msg =
    match b_res with Error (Engine.Fetch.Blocked m) -> m | _ -> A.fail "expected fetch Blocked"
  in
  A.(check bool)
    "flagged sentinel absent from blocked error" false
    (contains ~haystack:err_msg ~needle:flagged_sentinel);
  A.(check int) "no fetch.ok on block" 0 (List.length (events b_lines "fetch.ok"));
  A.(check int) "no fetch.content on block" 0 (List.length (events b_lines "fetch.content"));
  A.(check bool)
    "flagged sentinel absent from all fetch block logs" false
    (contains ~haystack:(all_logs_text b_lines) ~needle:flagged_sentinel)

let () =
  A.run "log-field-sets"
    [
      ( "search.ok",
        [
          A.test_case "fixed fields, content logging off" `Quick
            test_search_ok_field_set_with_content_off;
          A.test_case "fixed fields, content logging on" `Quick
            test_search_ok_field_set_with_content_on;
        ] );
      ( "fetch.ok",
        [
          A.test_case "fixed fields, content logging off" `Quick
            test_fetch_ok_field_set_with_content_off;
          A.test_case "fixed fields, content logging on" `Quick
            test_fetch_ok_field_set_with_content_on;
        ] );
      ( "safety no-leak",
        [
          A.test_case "search blocked/quarantined never leaks sentinel with log_content=true" `Quick
            test_safety_search_no_leak_with_content_on;
          A.test_case "fetch blocked/quarantined never leaks sentinel with log_content=true" `Quick
            test_safety_fetch_no_leak_with_content_on;
        ] );
    ]
