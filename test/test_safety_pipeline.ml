(* End-to-end safety pipeline tests: Engine.Search, Engine.Fetch, Agent.answer,
   Server MCP + REST, Usage spend/Prometheus accounting, and a real loopback
   HTTP classifier behind the endpoint-scoped safety grant. *)

module Agent = Seekwright.Agent
module Caps = Mcp_caps
module Config = Seekwright.Config
module Engine = Seekwright.Engine
module Factory = Seekwright_factory.Factory
module Model = Seekwright.Model
module Provider = Seekwright.Provider
module Safety = Seekwright.Safety
module Server = Seekwright.Server
module Usage = Seekwright.Usage
module A = Alcotest
open Test_support

let () = Mirage_crypto_rng_unix.use_default ()

let now_fixed = 1_768_478_400.0
let now () = now_fixed

let make_clock () =
  let cur = ref 100.0 in
  fun () ->
    let v = !cur in
    cur := v +. 0.012;
    v

let field key = function
  | `Assoc kvs -> ( match List.assoc_opt key kvs with Some v -> v | None -> `Null)
  | _ -> `Null

type captured_log = { event : string; fields : (string * Yojson.Safe.t) list }

let sink lines : Engine.log = fun _level event fields -> lines := { event; fields } :: !lines

let events lines name = List.filter (fun (l : captured_log) -> l.event = name) (List.rev !lines)

let make_safety_cfg ?(enabled = true) ?(default_mode = Config.Safety_warn)
    ?(endpoint = Some "http://safety.test:8081") ?(on_error = Config.Fail_open)
    ?(warn_threshold = 0.50) ?(block_threshold = 0.85) ?(allow_caller_downgrade = true) () :
    Config.safety_config =
  {
    Config.default_safety_config with
    enabled;
    default_mode;
    endpoint;
    on_error;
    warn_threshold;
    block_threshold;
    allow_caller_downgrade;
  }

let make_config ?(providers = [ "serper" ]) ?default_provider ?search_fallback
    ?(fetch_enabled = true) ?(agent_enabled = false) ?(log_content = false) ?safety () =
  let provider_entries =
    List.map (fun n -> (n, { Config.default_provider_config with enabled = true })) providers
  in
  let search = { Config.default_search_config with fallback = search_fallback } in
  let fetch = { Config.default_fetch_config with enabled = fetch_enabled } in
  let agent =
    if agent_enabled then
      {
        Config.default_agent_config with
        enabled = true;
        base_url = Some "https://model.test/v1";
        model = Some "stub-model";
        cost_per_1k_in = Some 0.001;
        cost_per_1k_out = Some 0.002;
      }
    else Config.default_agent_config
  in
  let logging = { Config.default_logging_config with log_content } in
  match
    Config.resolve ~providers:provider_entries ?default_provider ~search ~fetch ~agent ~logging
      ?safety ()
  with
  | Ok cfg -> cfg
  | Error msg -> A.failf "config rejected: %s" msg

let score_payload ~score_of body =
  let items =
    match Yojson.Safe.from_string body with
    | `Assoc kvs -> ( match List.assoc_opt "items" kvs with Some (`List xs) -> xs | _ -> [])
    | _ -> []
  in
  let rows =
    List.filter_map
      (function
        | `Assoc kvs -> (
            match (List.assoc_opt "id" kvs, List.assoc_opt "text" kvs) with
            | Some (`String id), Some (`String text) ->
                let score = score_of text in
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
  Yojson.Safe.to_string (`Assoc [ ("results", `List rows) ])

let stub_safety_net ?(calls = ref 0) ?(fail : Caps.Error.t option) ?(status = 200) ~score_of () :
    Provider.Net.t =
  {
    Provider.Net.request =
      (fun (req : Caps.Authority.Net.request) ->
        incr calls;
        match fail with
        | Some err -> Error err
        | None ->
            let body =
              if status >= 200 && status < 300 then
                score_payload ~score_of (Option.value ~default:"{}" req.body)
              else {|{"error":"upstream"}|}
            in
            Ok
              {
                Caps.Authority.Net.status;
                headers = [ ("content-type", "application/json") ];
                body;
              });
  }

let default_score_of text =
  if contains ~haystack:text ~needle:"HIGH_RISK" then 0.95
  else if contains ~haystack:text ~needle:"WARN_RISK" then 0.65
  else 0.05

let make_hit ?snippet ?text ?uncapped_chars title url : Provider.hit =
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
        image_url = None;
        thumbnail_url = None;
        width = None;
        height = None;
        source = None;
      };
    uncapped_chars;
  }

let make_provider ~name ?(cost_usd = Some 0.005) ?answer ?notice ?fail ?(calls = ref 0) hits :
    Provider.t =
  (module struct
    let name = name
    let supports_images = false

    let search _q =
      incr calls;
      match fail with
      | Some err -> Error err
      | None -> Ok { Provider.provider = name; results = hits; answer; cost_usd; notice }

    let aclose () = ()
  end : Provider.S)

let mk_query q : Model.search_query =
  {
    Model.query = q;
    search_type = Model.Web;
    max_results = 5;
    include_domains = [];
    exclude_domains = [];
    country = None;
    language = None;
    recency = None;
    safe_search = None;
  }

let mk_usage () = match Usage.create ~now () with Ok u -> u | Error msg -> A.failf "usage: %s" msg

let stub_readers ?(parse_calls = ref 0) ?(passages = []) () : Engine.Fetch.Readers.t =
  {
    parse_path =
      (fun _ ->
        incr parse_calls;
        Ok ());
    render_schema = (fun _ -> None);
    select_paths = (fun ~text:_ ~path:_ ~max_chars:_ -> ([], 0));
    select_passages = (fun ~text:_ ~query:_ ~max_chars:_ -> (passages, 0));
  }

let make_page ?(url = "https://example.test/page") ?(title = Some "Page Title")
    ?(text = "Clean body text " ^ String.make 240 'a') ?(truncated = false) ?total_chars ?image () :
    Engine.Fetch.page =
  {
    url;
    title;
    text;
    content_type = Some "text/html";
    status_code = 200;
    truncated;
    total_chars = Option.value ~default:(String.length text) total_chars;
    path_addressable = false;
    image;
  }

let make_fetcher ?(name = "http") ?cost_usd ?(calls = ref 0) fn : Engine.Fetch.fetcher =
  {
    name;
    cost_usd;
    fetch =
      (fun ~url ~offset ~max_chars ->
        incr calls;
        fn ~url ~offset ~max_chars);
    aclose = (fun () -> ());
  }

let stub_model_net ?(calls = ref 0) ?(prose = "Grounded answer [1].") () : Provider.Net.t =
  {
    Provider.Net.request =
      (fun _req ->
        incr calls;
        let body =
          Yojson.Safe.to_string
            (`Assoc
               [
                 ( "choices",
                   `List
                     [
                       `Assoc
                         [
                           ("message", `Assoc [ ("content", `String prose) ]);
                           ("finish_reason", `String "stop");
                         ];
                     ] );
                 ("usage", `Assoc [ ("prompt_tokens", `Int 100); ("completion_tokens", `Int 25) ]);
               ])
        in
        Ok
          {
            Caps.Authority.Net.status = 200;
            headers = [ ("content-type", "application/json") ];
            body;
          });
  }

(* {1 Engine.Search pipeline} *)

let test_search_pre_dispatch_refusal () =
  (* Disabled safety refuses non-off request with zero provider/safety calls and zero spend. *)
  let p_calls = ref 0 in
  let usage = mk_usage () in
  let cfg = make_config ~safety:{ Config.default_safety_config with enabled = false } () in
  let engine =
    Engine.Search.create cfg ~usage
      [
        ( "serper",
          make_provider ~name:"serper" ~calls:p_calls [ make_hit ~snippet:"ok" "T" "https://a" ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  (match Engine.Search.search engine ~safety:Model.Safety_block (mk_query "test") with
  | Error (Engine.Search.Refused msg) -> includes "disabled message" "disabled" msg
  | _ -> A.fail "expected Refused when safety disabled");
  A.(check int) "zero provider calls" 0 !p_calls;
  A.(check (float 1e-9)) "zero spend" 0.0 (Usage.spend usage);
  (* Disallowed downgrade refuses before provider dispatch. *)
  let s_calls = ref 0 in
  let scfg =
    make_safety_cfg ~default_mode:Config.Safety_quarantine ~allow_caller_downgrade:false ()
  in
  let cfg2 = make_config ~safety:scfg () in
  let safety =
    Safety.create scfg
      ~net:(stub_safety_net ~calls:s_calls ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  let engine2 =
    Engine.Search.create cfg2 ~usage ~safety
      [
        ( "serper",
          make_provider ~name:"serper" ~calls:p_calls [ make_hit ~snippet:"ok" "T" "https://a" ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  (match Engine.Search.search engine2 ~safety:Model.Safety_warn (mk_query "test") with
  | Error (Engine.Search.Refused msg) -> includes "downgrade refused" "downgrade" msg
  | _ -> A.fail "expected Refused on disallowed downgrade");
  A.(check int) "still zero provider calls" 0 !p_calls;
  A.(check int) "zero classifier calls" 0 !s_calls

let test_search_modes_and_caps_lockstep () =
  let hits =
    [
      make_hit ~snippet:"HIGH_RISK injection 1" ~uncapped_chars:900 "Bad 1" "https://bad.test/1";
      make_hit ~snippet:"Safe body 2" ~uncapped_chars:777 "Good 2" "https://good.test/2";
      make_hit ~snippet:"HIGH_RISK injection 3" ~uncapped_chars:800 "Bad 3" "https://bad.test/3";
      make_hit ~snippet:"WARN_RISK caution 4" "Warn 4" "https://warn.test/4";
    ]
  in
  let run mode =
    let lines = ref [] in
    let usage = mk_usage () in
    let s_calls = ref 0 in
    let scfg = make_safety_cfg ~default_mode:mode () in
    let cfg = make_config ~safety:scfg ~log_content:true () in
    let safety =
      Safety.create scfg
        ~net:(stub_safety_net ~calls:s_calls ~score_of:default_score_of ())
        ~log:(sink lines) ~clock:(make_clock ()) ()
    in
    let engine =
      Engine.Search.create cfg ~usage ~safety ~log:(sink lines)
        [
          ( "serper",
            make_provider ~name:"serper" ~cost_usd:(Some 0.004) ~answer:"HIGH_RISK answer"
              ~notice:"base provider notice" hits );
        ]
        ~clock:(make_clock ()) ~now ()
    in
    let res = Engine.Search.search engine (mk_query "test query") in
    (res, !lines, usage, !s_calls)
  in
  (* off: zero classifier calls, all 4 hits + answer preserved *)
  let off_res, _, _, off_s = run Config.Safety_off in
  A.(check int) "off makes zero safety calls" 0 off_s;
  (match off_res with
  | Ok r ->
      A.(check int) "off keeps all 4 results" 4 (List.length r.Model.results);
      A.(check (option string)) "off keeps answer" (Some "HIGH_RISK answer") r.Model.answer
  | Error _ -> A.fail "off should succeed");
  (* warn: keeps all 4 hits + answer, combines base_notice + safety_notice with "; " *)
  let warn_res, _, warn_usage, _ = run Config.Safety_warn in
  (match warn_res with
  | Ok r ->
      A.(check int) "warn keeps all 4 results" 4 (List.length r.Model.results);
      let n = Option.value ~default:"" r.Model.notice in
      includes "base notice preserved" "base provider notice; safety warn:" n
  | Error _ -> A.fail "warn should succeed");
  includes "prom search warn" {|seekwright_safety_checks_total{tool="search",action="warn"} 1|}
    (Usage.to_prometheus warn_usage);
  (* quarantine: removes bad 1, bad 3, and answer; log_caps lockstep preserves Good 2's uncapped_chars=777 *)
  let q_res, q_lines, q_usage, _ = run Config.Safety_quarantine in
  (match q_res with
  | Ok r ->
      A.(check int) "quarantine leaves 2 surviving results" 2 (List.length r.Model.results);
      A.(check (option string)) "quarantine strips unsafe answer" None r.Model.answer;
      let n = Option.value ~default:"" r.Model.notice in
      includes "combined notice" "base provider notice; safety quarantine:" n
  | Error _ -> A.fail "quarantine should succeed");
  let caps = events (ref q_lines) "search.cap" in
  A.(check int) "exactly 1 surviving capped result logged" 1 (List.length caps);
  (match caps with
  | [ cap_line ] ->
      A.(check int)
        "surviving Good 2 is rank 1" 1
        (match List.assoc_opt "rank" cap_line.fields with Some (`Int n) -> n | _ -> -1);
      A.(check int)
        "uncapped_chars stayed paired with Good 2" 777
        (match List.assoc_opt "uncapped_chars" cap_line.fields with Some (`Int n) -> n | _ -> -1)
  | _ -> A.fail "expected one search.cap event");
  let recent = items (get "recent" (Usage.snapshot q_usage)) in
  A.(check int) "usage recorded surviving result count 2" 2 (int (get "results" (List.hd recent)));
  (* block: short-circuits before log_ok/log_caps/log_content, preserves upstream spend *)
  let b_res, b_lines, b_usage, _ = run Config.Safety_block in
  (match b_res with
  | Error (Engine.Search.Blocked msg) -> includes "block msg" "safety block:" msg
  | _ -> A.fail "expected Blocked");
  A.(check int) "no search.ok on block" 0 (List.length (events (ref b_lines) "search.ok"));
  A.(check int) "no search.cap on block" 0 (List.length (events (ref b_lines) "search.cap"));
  A.(check int) "no search.result on block" 0 (List.length (events (ref b_lines) "search.result"));
  A.(check (float 1e-9)) "upstream spend preserved on block" 0.004 (Usage.spend b_usage);
  let b_entry = List.hd (items (get "recent" (Usage.snapshot b_usage))) in
  A.(check string) "SafetyBlocked error class" "SafetyBlocked" (str (get "error" b_entry));
  A.(check int) "results=0 on block" 0 (int (get "results" b_entry))

let test_search_fallback_spend_and_fail_open_closed () =
  let run_err on_error =
    let usage = mk_usage () in
    let scfg = make_safety_cfg ~default_mode:Config.Safety_block ~on_error () in
    let cfg =
      make_config ~providers:[ "serper"; "tavily" ] ~default_provider:"serper"
        ~search_fallback:[ "tavily" ] ~safety:scfg ()
    in
    let net =
      stub_safety_net
        ~fail:(Caps.Error.make Caps.Error.Timeout ~message:"timeout")
        ~score_of:default_score_of ()
    in
    let safety = Safety.create scfg ~net ~clock:(make_clock ()) () in
    let p1 =
      make_provider ~name:"serper" ~fail:(Provider.provider_error ~provider:"serper" "HTTP 503") []
    in
    let p2 =
      make_provider ~name:"tavily" ~cost_usd:(Some 0.008)
        [ make_hit ~snippet:"HIGH_RISK" "T" "https://e.test/1" ]
    in
    let engine =
      Engine.Search.create cfg ~usage ~safety
        [ ("serper", p1); ("tavily", p2) ]
        ~clock:(make_clock ()) ~now ()
    in
    let res = Engine.Search.search engine (mk_query "fallback test") in
    (res, usage)
  in
  (* fail_open: returns unscreened with safety notice and error_open metric *)
  let open_res, open_usage = run_err Config.Fail_open in
  (match open_res with
  | Ok r ->
      includes "fail_open notice" "fail_open" (Option.value ~default:"" r.Model.notice);
      A.(check int) "results returned unscreened" 1 (List.length r.Model.results)
  | Error _ -> A.fail "fail_open should succeed");
  includes "prom error_open" {|seekwright_safety_checks_total{tool="search",action="error_open"} 1|}
    (Usage.to_prometheus open_usage);
  (* fail_closed: returns Failed, preserves tavily's cost_usd=0.008 + fell_back=true + SafetyError *)
  let closed_res, closed_usage = run_err Config.Fail_closed in
  (match closed_res with
  | Error (Engine.Search.Failed msg) -> includes "fail_closed msg" "safety screening failed" msg
  | _ -> A.fail "fail_closed should return Failed");
  A.(check (float 1e-9)) "real fallback cost preserved" 0.008 (Usage.spend closed_usage);
  let entry = List.hd (items (get "recent" (Usage.snapshot closed_usage))) in
  A.(check string) "provider is fallback tavily" "tavily" (str (get "provider" entry));
  A.(check bool) "fell_back preserved" true (bool (get "fell_back" entry));
  A.(check string) "error is SafetyError" "SafetyError" (str (get "error" entry));
  A.(check int) "results=0 on SafetyError" 0 (int (get "results" entry));
  includes "prom error_closed"
    {|seekwright_safety_checks_total{tool="search",action="error_closed"} 1|}
    (Usage.to_prometheus closed_usage)

(* {1 Engine.Fetch pipeline} *)

let test_fetch_pre_dispatch_refusal () =
  let f_calls = ref 0 in
  let parse_calls = ref 0 in
  let preflight_calls = ref 0 in
  let cfg = make_config ~safety:{ Config.default_safety_config with enabled = false } () in
  let cache : Engine.Fetch.Cache.t =
    {
      preflight =
        (fun url ->
          incr preflight_calls;
          Ok url);
      read = (fun ~rung:_ ~url:_ ~offset:_ ~max_chars:_ ~dispatch:_ -> assert false);
    }
  in
  let fetcher =
    make_fetcher ~calls:f_calls (fun ~url:_ ~offset:_ ~max_chars:_ -> Ok (make_page ()))
  in
  let engine =
    match
      Engine.Fetch.create cfg fetcher ~readers:(stub_readers ~parse_calls ()) ~cache
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match
     Engine.Fetch.fetch engine ~provider:"unknown-rung" ~path:"$.a" ~safety:Model.Safety_block
       "https://example.test/page"
   with
  | Error (Engine.Fetch.Refused msg) -> includes "safety disabled before resolve" "disabled" msg
  | _ -> A.fail "expected Refused before resolve/parse_path/preflight");
  A.(check int) "zero fetcher calls" 0 !f_calls;
  A.(check int) "zero parse_path calls" 0 !parse_calls;
  A.(check int) "zero preflight calls" 0 !preflight_calls

let test_fetch_modes_matches_image_past_end_and_cache_spend () =
  (* Untitled image and past_end make 0 classifier calls (image bytes and unreturned text are not screened). *)
  let s_calls = ref 0 in
  let scfg = make_safety_cfg ~default_mode:Config.Safety_block () in
  let cfg = make_config ~safety:scfg () in
  let safety =
    Safety.create scfg
      ~net:(stub_safety_net ~calls:s_calls ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  let img_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok
          (make_page ~url ~title:None ~text:""
             ~image:{ Engine.Fetch.media_type = "image/png"; body = "\x89PNG\r\n" }
             ()))
  in
  let img_engine =
    match
      Engine.Fetch.create cfg img_fetcher ~readers:(stub_readers ()) ~safety ~clock:(make_clock ())
        ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch img_engine "https://example.test/img.png" with
  | Ok r -> A.(check bool) "image returned" true (r.Model.image <> None)
  | Error _ -> A.fail "image fetch should succeed");
  A.(check int) "untitled image skipped safety classifier" 0 !s_calls;
  let short_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok (make_page ~url ~title:None ~text:"HIGH_RISK" ~total_chars:9 ()))
  in
  let past_engine =
    match
      Engine.Fetch.create cfg short_fetcher ~readers:(stub_readers ()) ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch past_engine ~offset:50 "https://example.test/short" with
  | Ok r -> A.(check (option string)) "past_end empty text" (Some "") r.Model.text
  | Error _ -> A.fail "past_end should succeed");
  A.(check int) "untitled past_end skipped safety classifier" 0 !s_calls;

  (* Flagged titles on image and past_end are still screened (blocked under block, withheld under quarantine). *)
  let img_bad_title_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok
          (make_page ~url ~title:(Some "HIGH_RISK image title") ~text:""
             ~image:{ Engine.Fetch.media_type = "image/png"; body = "\x89PNG\r\n" }
             ()))
  in
  let img_block_usage = mk_usage () in
  let img_block_engine =
    match
      Engine.Fetch.create cfg img_bad_title_fetcher ~readers:(stub_readers ())
        ~usage:img_block_usage ~safety ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch img_block_engine "https://example.test/bad-img.png" with
  | Error (Engine.Fetch.Blocked msg) -> includes "image title blocked" "safety block:" msg
  | _ -> A.fail "expected Fetch.Blocked on flagged image title");
  let img_block_entry = List.hd (items (get "recent" (Usage.snapshot img_block_usage))) in
  A.(check string) "image SafetyBlocked class" "SafetyBlocked" (str (get "error" img_block_entry));
  let past_bad_title_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok (make_page ~url ~title:(Some "HIGH_RISK past_end title") ~text:"clean" ~total_chars:5 ()))
  in
  let past_block_usage = mk_usage () in
  let past_block_engine =
    match
      Engine.Fetch.create cfg past_bad_title_fetcher ~readers:(stub_readers ())
        ~usage:past_block_usage ~safety ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch past_block_engine ~offset:50 "https://example.test/bad-short" with
  | Error (Engine.Fetch.Blocked msg) -> includes "past_end title blocked" "safety block:" msg
  | _ -> A.fail "expected Fetch.Blocked on flagged past_end title");
  let past_block_entry = List.hd (items (get "recent" (Usage.snapshot past_block_usage))) in
  A.(check string)
    "past_end SafetyBlocked class" "SafetyBlocked"
    (str (get "error" past_block_entry));
  let q_title_scfg = make_safety_cfg ~default_mode:Config.Safety_quarantine () in
  let q_title_cfg = make_config ~safety:q_title_scfg () in
  let q_title_safety =
    Safety.create q_title_scfg
      ~net:(stub_safety_net ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  let img_quarantine_engine =
    match
      Engine.Fetch.create q_title_cfg img_bad_title_fetcher ~readers:(stub_readers ())
        ~safety:q_title_safety ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch img_quarantine_engine "https://example.test/q-img.png" with
  | Ok r ->
      A.(check (option string)) "quarantined image title withheld" None r.Model.title;
      A.(check bool) "image bytes still returned" true (r.Model.image <> None);
      let n = Option.value ~default:"" r.Model.notice in
      includes "image quarantine notice" "safety quarantine:" n;
      includes "image notice preserved" "image/png" n
  | Error _ -> A.fail "quarantined image title should succeed");
  let past_quarantine_engine =
    match
      Engine.Fetch.create q_title_cfg past_bad_title_fetcher ~readers:(stub_readers ())
        ~safety:q_title_safety ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch past_quarantine_engine ~offset:50 "https://example.test/q-short" with
  | Ok r ->
      A.(check (option string)) "quarantined past_end title withheld" None r.Model.title;
      A.(check (option string)) "past_end empty text preserved" (Some "") r.Model.text;
      let n = Option.value ~default:"" r.Model.notice in
      includes "past_end notice preserved" "past the end" n;
      includes "past_end quarantine notice" "safety quarantine:" n
  | Error _ -> A.fail "quarantined past_end title should succeed");

  (* Matches mode: quarantine removes unsafe match, keeps clean match, does not screen full text. *)
  let q_scfg = make_safety_cfg ~default_mode:Config.Safety_quarantine () in
  let q_cfg = make_config ~safety:q_scfg ~log_content:true () in
  let q_lines = ref [] in
  let q_safety =
    Safety.create q_scfg
      ~net:(stub_safety_net ~score_of:default_score_of ())
      ~log:(sink q_lines) ~clock:(make_clock ()) ()
  in
  let match_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok
          (make_page ~url ~title:(Some "Clean Title")
             ~text:("HIGH_RISK outside match " ^ String.make 240 'x')
             ~truncated:true ()))
  in
  let readers = stub_readers ~passages:[ (10, "Clean passage"); (40, "HIGH_RISK passage") ] () in
  let match_engine =
    match
      Engine.Fetch.create q_cfg match_fetcher ~readers ~safety:q_safety ~log:(sink q_lines)
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch match_engine ~query:"passage" "https://example.test/doc" with
  | Ok r -> (
      A.(check (option string)) "text is None in matches mode" None r.Model.text;
      match r.Model.matches with
      | Some [ m ] -> A.(check string) "only clean match kept" "Clean passage" m.Model.text
      | _ -> A.fail "expected 1 surviving match")
  | Error _ -> A.fail "matches quarantine should succeed");

  (* Whole-page text quarantine: truncated becomes false, surviving chars=0. *)
  let q_usage = mk_usage () in
  let bad_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok
          (make_page ~url ~title:(Some "Clean Title")
             ~text:("HIGH_RISK body " ^ String.make 240 'z')
             ~truncated:true ()))
  in
  let bad_engine =
    match
      Engine.Fetch.create q_cfg bad_fetcher ~readers:(stub_readers ()) ~usage:q_usage
        ~safety:q_safety ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  (match Engine.Fetch.fetch bad_engine "https://example.test/bad" with
  | Ok r ->
      A.(check (option string)) "text quarantined" None r.Model.text;
      A.(check bool) "truncated=false when text=None && matches=None" false r.Model.truncated;
      includes "quarantine notice" "safety quarantine:" (Option.value ~default:"" r.Model.notice)
  | Error _ -> A.fail "whole-page quarantine should succeed");
  let q_entry = List.hd (items (get "recent" (Usage.snapshot q_usage))) in
  A.(check int) "surviving chars=0 when text quarantined" 0 (int (get "chars" q_entry));

  (* Fallback spend preservation: uncached blocked preserves rung cost_usd & fallback; cached has no cost_usd. *)
  let run_block ~cached =
    let usage = mk_usage () in
    let b_scfg = make_safety_cfg ~default_mode:Config.Safety_block () in
    let b_cfg = make_config ~safety:b_scfg () in
    let b_safety =
      Safety.create b_scfg
        ~net:(stub_safety_net ~score_of:default_score_of ())
        ~clock:(make_clock ()) ()
    in
    let local =
      make_fetcher ~name:"http" (fun ~url:_ ~offset:_ ~max_chars:_ ->
          Error (Engine.Fetch.Provider (Provider.provider_error ~provider:"http" "HTTP 403")))
    in
    let paid_fallback =
      make_fetcher ~name:"jina" ~cost_usd:0.003 (fun ~url ~offset:_ ~max_chars:_ ->
          Ok (make_page ~url ~text:("HIGH_RISK paid page " ^ String.make 240 'p') ()))
    in
    let cache : Engine.Fetch.Cache.t =
      {
        preflight = (fun u -> Ok u);
        read =
          (fun ~rung:_ ~url:_ ~offset ~max_chars ~dispatch ->
            Result.map (fun p -> (p, cached)) (dispatch ~offset ~max_chars));
      }
    in
    let engine =
      match
        Engine.Fetch.create b_cfg local ~readers:(stub_readers ()) ~cache ~usage ~safety:b_safety
          ~fallbacks:[ paid_fallback ] ~clock:(make_clock ()) ~now ()
      with
      | Ok e -> e
      | Error m -> A.fail m
    in
    let res = Engine.Fetch.fetch engine ~provider:"jina" "https://example.test/paid" in
    (res, usage)
  in
  let uncached_res, uncached_usage = run_block ~cached:false in
  (match uncached_res with
  | Error (Engine.Fetch.Blocked msg) -> includes "fetch block" "safety block:" msg
  | _ -> A.fail "expected Fetch.Blocked");
  A.(check (float 1e-9)) "uncached fallback spend preserved" 0.003 (Usage.spend uncached_usage);
  let u_entry = List.hd (items (get "recent" (Usage.snapshot uncached_usage))) in
  A.(check string) "fallback preserved" "jina" (str (get "fallback" u_entry));
  A.(check string) "SafetyBlocked class" "SafetyBlocked" (str (get "error" u_entry));
  A.(check int) "chars=0" 0 (int (get "chars" u_entry));
  let cached_res, cached_usage = run_block ~cached:true in
  (match cached_res with
  | Error (Engine.Fetch.Blocked _) -> ()
  | _ -> A.fail "expected cached Blocked");
  A.(check (float 1e-9)) "cached blocked spend is 0" 0.0 (Usage.spend cached_usage);
  let c_entry = List.hd (items (get "recent" (Usage.snapshot cached_usage))) in
  A.(check bool) "cached blocked omits cost_usd" true (get "cost_usd" c_entry = `Null);

  (* Fetch fail_open vs fail_closed (SafetyError preserves fallback spend). *)
  let run_fetch_err on_error =
    let usage = mk_usage () in
    let err_scfg = make_safety_cfg ~default_mode:Config.Safety_block ~on_error () in
    let err_cfg = make_config ~safety:err_scfg () in
    let err_safety =
      Safety.create err_scfg
        ~net:(stub_safety_net ~status:503 ~score_of:default_score_of ())
        ~clock:(make_clock ()) ()
    in
    let local =
      make_fetcher ~name:"http" (fun ~url:_ ~offset:_ ~max_chars:_ -> Ok (make_page ()))
    in
    let paid =
      make_fetcher ~name:"jina" ~cost_usd:0.006 (fun ~url ~offset:_ ~max_chars:_ ->
          Ok (make_page ~url ~text:("Some page text " ^ String.make 240 'q') ()))
    in
    let engine =
      match
        Engine.Fetch.create err_cfg local ~readers:(stub_readers ()) ~usage ~safety:err_safety
          ~fallbacks:[ paid ] ~clock:(make_clock ()) ~now ()
      with
      | Ok e -> e
      | Error m -> A.fail m
    in
    (Engine.Fetch.fetch engine ~provider:"jina" "https://example.test/err", usage)
  in
  let f_open, f_open_usage = run_fetch_err Config.Fail_open in
  (match f_open with
  | Ok r -> includes "fetch fail_open notice" "fail_open" (Option.value ~default:"" r.Model.notice)
  | Error _ -> A.fail "fetch fail_open should succeed");
  includes "prom fetch error_open"
    {|seekwright_safety_checks_total{tool="fetch",action="error_open"} 1|}
    (Usage.to_prometheus f_open_usage);
  let f_closed, f_closed_usage = run_fetch_err Config.Fail_closed in
  (match f_closed with
  | Error (Engine.Fetch.Failed msg) -> includes "fetch fail_closed" "safety screening failed" msg
  | _ -> A.fail "fetch fail_closed should fail");
  A.(check (float 1e-9)) "fetch fail_closed preserves rung spend" 0.006 (Usage.spend f_closed_usage);
  let fc_entry = List.hd (items (get "recent" (Usage.snapshot f_closed_usage))) in
  A.(check string) "fetch SafetyError class" "SafetyError" (str (get "error" fc_entry));
  A.(check string) "fetch fallback preserved on SafetyError" "jina" (str (get "fallback" fc_entry));
  includes "prom fetch error_closed"
    {|seekwright_safety_checks_total{tool="fetch",action="error_closed"} 1|}
    (Usage.to_prometheus f_closed_usage)

(* {1 Agent.answer pipeline} *)

let with_agent_key f =
  Unix.putenv "SEEKWRIGHT_AGENT_API_KEY" "sk-test-safety";
  Fun.protect f ~finally:(fun () -> Unix.putenv "SEEKWRIGHT_AGENT_API_KEY" "")

let test_agent_pre_dispatch_refusal () =
  with_agent_key @@ fun () ->
  let p_calls = ref 0 in
  let m_calls = ref 0 in
  let usage = mk_usage () in
  let cfg =
    make_config ~agent_enabled:true ~safety:{ Config.default_safety_config with enabled = false } ()
  in
  let search =
    Engine.Search.create cfg ~usage
      [
        ( "serper",
          make_provider ~name:"serper" ~calls:p_calls [ make_hit ~snippet:"ok" "T" "https://a" ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let agent =
    Agent.create cfg
      ~net:(stub_model_net ~calls:m_calls ())
      search ~usage ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer agent ~query:"test question" ~safety:Model.Safety_block () with
  | Error (Agent.Refused msg) -> includes "disabled refused" "disabled" msg
  | _ -> A.fail "expected Agent.Refused");
  A.(check int) "zero search calls" 0 !p_calls;
  A.(check int) "zero model calls" 0 !m_calls;
  A.(check int) "zero journal lines" 0 (List.length (items (get "recent" (Usage.snapshot usage))))

let test_agent_immediate_abort_on_search_and_fetch_block () =
  with_agent_key @@ fun () ->
  (* 1. Search.Blocked on step 1 aborts immediately: no extra_queries, no fetch, no model call. *)
  let p_calls = ref 0 in
  let f_calls = ref 0 in
  let m_calls = ref 0 in
  let usage = mk_usage () in
  let scfg = make_safety_cfg ~default_mode:Config.Safety_block () in
  let cfg = make_config ~agent_enabled:true ~safety:scfg () in
  let safety =
    Safety.create scfg
      ~net:(stub_safety_net ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  let search =
    Engine.Search.create cfg ~usage ~safety
      [
        ( "serper",
          make_provider ~name:"serper" ~calls:p_calls ~cost_usd:(Some 0.002)
            [ make_hit ~snippet:"HIGH_RISK snippet" "Bad" "https://bad.test/1" ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let fetcher =
    make_fetcher ~calls:f_calls (fun ~url ~offset:_ ~max_chars:_ -> Ok (make_page ~url ()))
  in
  let fetch =
    match
      Engine.Fetch.create cfg fetcher ~readers:(stub_readers ()) ~usage ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let agent =
    Agent.create cfg
      ~net:(stub_model_net ~calls:m_calls ())
      search ~fetch_engine:fetch ~usage ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer agent ~query:"q1" ~extra_queries:[ "q2"; "q3" ] ~depth:Model.Report () with
  | Error (Agent.Blocked msg) -> includes "search block propagated" "safety block:" msg
  | _ -> A.fail "expected Agent.Blocked on Search.Blocked");
  A.(check int) "stopped after first search (no extra_queries)" 1 !p_calls;
  A.(check int) "no page fetches" 0 !f_calls;
  A.(check int) "zero model calls" 0 !m_calls;
  let answer_line =
    List.find (fun e -> str (get "tool" e) = "answer") (items (get "recent" (Usage.snapshot usage)))
  in
  A.(check string)
    "answer journal records SafetyBlocked" "SafetyBlocked"
    (str (get "error" answer_line));
  A.(check bool) "zero model cost" true (get "model_cost_usd" answer_line = `Null);

  (* 2. Fetch.Blocked on page 1 aborts immediately: no page 2 fetch, no model call. *)
  let f2_calls = ref 0 in
  let m2_calls = ref 0 in
  let usage2 = mk_usage () in
  let search2 =
    Engine.Search.create cfg ~usage:usage2 ~safety
      [
        ( "serper",
          make_provider ~name:"serper"
            [
              make_hit ~snippet:"clean snippet 1" "Good 1" "https://one.test/1";
              make_hit ~snippet:"clean snippet 2" "Good 2" "https://two.test/2";
            ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let fetcher2 =
    make_fetcher ~calls:f2_calls (fun ~url ~offset:_ ~max_chars:_ ->
        Ok (make_page ~url ~text:("HIGH_RISK page body " ^ String.make 240 'b') ()))
  in
  let fetch2 =
    match
      Engine.Fetch.create cfg fetcher2 ~readers:(stub_readers ()) ~usage:usage2 ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let agent2 =
    Agent.create cfg
      ~net:(stub_model_net ~calls:m2_calls ())
      search2 ~fetch_engine:fetch2 ~usage:usage2 ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer agent2 ~query:"report q" ~depth:Model.Report () with
  | Error (Agent.Blocked msg) -> includes "fetch block propagated" "safety block:" msg
  | _ -> A.fail "expected Agent.Blocked on Fetch.Blocked");
  A.(check int) "stopped after first blocked page" 1 !f2_calls;
  A.(check int) "zero model calls" 0 !m2_calls

let test_agent_quarantine_excludes_pages_and_forwards_notices () =
  with_agent_key @@ fun () ->
  let scfg = make_safety_cfg ~default_mode:Config.Safety_quarantine () in
  let cfg = make_config ~agent_enabled:true ~safety:scfg () in
  let safety =
    Safety.create scfg
      ~net:(stub_safety_net ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  (* Page 1 quarantined (must NOT fall back to snippet), page 2 clean (kept), search has WARN_RISK notice. *)
  let captured_material = ref "" in
  let model_net : Provider.Net.t =
    {
      Provider.Net.request =
        (fun req ->
          captured_material := Option.value ~default:"" req.body;
          (stub_model_net ~prose:"Answer from [1]." ()).request req);
    }
  in
  let search =
    Engine.Search.create cfg ~safety
      [
        ( "serper",
          make_provider ~name:"serper"
            [
              make_hit ~snippet:"UNSAFE_SNIPPET_MUST_NOT_APPEAR" "First" "https://bad-page.test/1";
              make_hit ~snippet:"WARN_RISK clean enough snippet" "Second" "https://good-page.test/2";
            ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        if contains ~haystack:url ~needle:"bad-page" then
          Ok (make_page ~url ~text:("HIGH_RISK page " ^ String.make 240 'x') ())
        else Ok (make_page ~url ~text:("SAFE_PAGE_CONTENT " ^ String.make 240 'y') ()))
  in
  let fetch =
    match
      Engine.Fetch.create cfg fetcher ~readers:(stub_readers ()) ~safety ~clock:(make_clock ()) ~now
        ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let agent =
    Agent.create cfg ~net:model_net search ~fetch_engine:fetch ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer agent ~query:"tell me" ~depth:Model.Report () with
  | Ok resp ->
      A.(check int) "only clean page counted as fetched" 1 resp.Model.fetched;
      excludes "quarantined page never fell back to snippet" "UNSAFE_SNIPPET_MUST_NOT_APPEAR"
        !captured_material;
      includes "surviving clean page reached model" "SAFE_PAGE_CONTENT" !captured_material;
      let notice = Option.value ~default:"" resp.Model.notice in
      includes "search safety notice forwarded" "safety warn:" notice;
      includes "fetch quarantine notice forwarded" "safety quarantine:" notice;
      excludes "quarantined page did not trigger skipped-pages notice" "could not be read" notice
  | Error _ -> A.fail "partial quarantine report should succeed");

  (* All pages quarantined: aborts before complete with zero model calls and bounded safety notice. *)
  let m_calls = ref 0 in
  let all_bad_fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok (make_page ~url ~text:("HIGH_RISK page " ^ String.make 240 'x') ()))
  in
  let all_bad_fetch =
    match
      Engine.Fetch.create cfg all_bad_fetcher ~readers:(stub_readers ()) ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let agent_all_bad =
    Agent.create cfg
      ~net:(stub_model_net ~calls:m_calls ())
      search ~fetch_engine:all_bad_fetch ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer agent_all_bad ~query:"tell me" ~depth:Model.Report () with
  | Error (Agent.Failed msg) -> includes "bounded safety notice" "safety quarantine:" msg
  | _ -> A.fail "all-quarantined report should abort");
  A.(check int) "zero model calls when all material quarantined" 0 !m_calls;

  (* Brief mode: forwards search safety notice; all-search-quarantined aborts with zero model calls. *)
  (match Agent.answer agent ~query:"brief q" ~depth:Model.Brief () with
  | Ok resp ->
      includes "brief forwards search safety notice" "safety warn:"
        (Option.value ~default:"" resp.Model.notice)
  | Error _ -> A.fail "brief with warn snippet should succeed");
  let brief_bad_calls = ref 0 in
  let brief_bad_search =
    Engine.Search.create cfg ~safety
      [
        ( "serper",
          make_provider ~name:"serper"
            [ make_hit ~snippet:"HIGH_RISK snippet" "Bad" "https://bad.test" ] );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let brief_bad_agent =
    Agent.create cfg
      ~net:(stub_model_net ~calls:brief_bad_calls ())
      brief_bad_search ~clock:(make_clock ()) ~now ()
  in
  (match Agent.answer brief_bad_agent ~query:"brief all bad" ~depth:Model.Brief () with
  | Error (Agent.Failed msg) -> includes "brief quarantine notice" "safety quarantine:" msg
  | _ -> A.fail "all-quarantined brief should abort");
  A.(check int) "zero model calls on brief all-quarantined" 0 !brief_bad_calls;

  (* Report mode: Fetch.Failed keeps existing skipped / Use_snippet fallback (snippet already screened). *)
  let failed_fetcher =
    make_fetcher (fun ~url:_ ~offset:_ ~max_chars:_ ->
        Error (Engine.Fetch.Provider (Provider.provider_error ~provider:"http" "HTTP 502")))
  in
  let failed_fetch =
    match
      Engine.Fetch.create cfg failed_fetcher ~readers:(stub_readers ()) ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let snippet_mat = ref "" in
  let snippet_model : Provider.Net.t =
    {
      Provider.Net.request =
        (fun req ->
          snippet_mat := Option.value ~default:"" req.body;
          (stub_model_net ~prose:"From snippet [1]." ()).request req);
    }
  in
  let fallback_agent =
    Agent.create cfg ~net:snippet_model search ~fetch_engine:failed_fetch ~clock:(make_clock ())
      ~now ()
  in
  match Agent.answer fallback_agent ~query:"fetch fail fallback" ~depth:Model.Report () with
  | Ok resp ->
      includes "screened snippet used when fetch fails" "WARN_RISK clean enough snippet"
        !snippet_mat;
      includes "skipped pages notice preserved" "could not be read"
        (Option.value ~default:"" resp.Model.notice)
  | Error _ -> A.fail "report with failed fetch should fall back to screened snippet"

(* {1 Server MCP + REST + loopback HTTP classifier} *)

let dispatch_mcp server line =
  match Mcp_kit.Server.dispatch_string server line with
  | Some resp -> Yojson.Safe.from_string resp
  | None -> `Null

let mcp_error_text resp =
  match field "content" (field "result" resp) with
  | `List [ block ] -> ( match field "text" block with `String s -> s | _ -> "")
  | _ -> ""

let test_server_mcp_and_rest_status_mapping () =
  with_agent_key @@ fun () ->
  let scfg = make_safety_cfg ~default_mode:Config.Safety_block ~allow_caller_downgrade:false () in
  let cfg = make_config ~agent_enabled:true ~safety:scfg () in
  let usage = mk_usage () in
  let safety =
    Safety.create scfg
      ~net:(stub_safety_net ~score_of:default_score_of ())
      ~usage ~clock:(make_clock ()) ()
  in
  let search =
    Engine.Search.create cfg ~usage ~safety
      [
        ( "serper",
          make_provider ~name:"serper" [ make_hit ~snippet:"HIGH_RISK hit" "T" "https://e.test/1" ]
        );
      ]
      ~clock:(make_clock ()) ~now ()
  in
  let fetcher =
    make_fetcher (fun ~url ~offset:_ ~max_chars:_ ->
        Ok (make_page ~url ~text:("HIGH_RISK fetch " ^ String.make 240 'x') ()))
  in
  let fetch =
    match
      Engine.Fetch.create cfg fetcher ~readers:(stub_readers ()) ~usage ~safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let agent =
    Agent.create cfg ~net:(stub_model_net ()) search ~fetch_engine:fetch ~usage
      ~clock:(make_clock ()) ~now ()
  in
  let app : Server.app =
    {
      config = cfg;
      search;
      usage;
      fetch = Some fetch;
      agent = Some agent;
      started_at = 0.0;
      mono_now = make_clock ();
      allowed_hosts = [];
      api_key = None;
      health = None;
    }
  in
  let mcp = match Server.mcp_server app with Ok s -> s | Error _ -> A.fail "mcp_server failed" in
  let post path body =
    Server.handle_custom app ~meth:"POST" ~path ~host:(Some "localhost") ~origin:None ~body
  in
  (* REST: 400 on disallowed downgrade (Refused), 422 on Blocked *)
  A.(check int)
    "search downgrade 400" 400 (post "/api/v1/search" {|{"query":"abc","safety":"off"}|}).status;
  A.(check int) "search blocked 422" 422 (post "/api/v1/search" {|{"query":"abc"}|}).status;
  A.(check int)
    "fetch downgrade 400" 400
    (post "/api/v1/fetch" {|{"url":"https://e.test/a","safety":"off"}|}).status;
  A.(check int) "fetch blocked 422" 422 (post "/api/v1/fetch" {|{"url":"https://e.test/a"}|}).status;
  A.(check int)
    "answer downgrade 400" 400 (post "/api/v1/answer" {|{"query":"abc","safety":"off"}|}).status;
  A.(check int) "answer blocked 422" 422 (post "/api/v1/answer" {|{"query":"abc"}|}).status;
  (* MCP: Invalid on Refused, Denied on Blocked *)
  let check_mcp_prefix label prefix payload =
    let resp = dispatch_mcp mcp payload in
    A.(check bool) (label ^ " isError") true (field "isError" (field "result" resp) = `Bool true);
    includes label prefix (mcp_error_text resp)
  in
  check_mcp_prefix "mcp search refused" "invalid: "
    {|{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"abc","safety":"off"}}}|};
  check_mcp_prefix "mcp search blocked" "denied: "
    {|{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"abc"}}}|};
  check_mcp_prefix "mcp fetch refused" "invalid: "
    {|{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"fetch","arguments":{"url":"https://e.test/a","safety":"off"}}}|};
  check_mcp_prefix "mcp fetch blocked" "denied: "
    {|{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"fetch","arguments":{"url":"https://e.test/a"}}}|};
  check_mcp_prefix "mcp answer refused" "invalid: "
    {|{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"answer","arguments":{"query":"abc","safety":"off"}}}|};
  check_mcp_prefix "mcp answer blocked" "denied: "
    {|{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"answer","arguments":{"query":"abc"}}}|};
  (* Fail-closed classifier error maps to REST 502 and MCP failed: *)
  let fc_scfg = make_safety_cfg ~default_mode:Config.Safety_block ~on_error:Config.Fail_closed () in
  let fc_cfg = make_config ~agent_enabled:true ~safety:fc_scfg () in
  let fc_safety =
    Safety.create fc_scfg
      ~net:(stub_safety_net ~status:503 ~score_of:default_score_of ())
      ~clock:(make_clock ()) ()
  in
  let fc_search =
    Engine.Search.create fc_cfg ~safety:fc_safety
      [ ("serper", make_provider ~name:"serper" [ make_hit ~snippet:"ok" "T" "https://e.test/1" ]) ]
      ~clock:(make_clock ()) ~now ()
  in
  let fc_fetch =
    match
      Engine.Fetch.create fc_cfg fetcher ~readers:(stub_readers ()) ~safety:fc_safety
        ~clock:(make_clock ()) ~now ()
    with
    | Ok e -> e
    | Error m -> A.fail m
  in
  let fc_agent =
    Agent.create fc_cfg ~net:(stub_model_net ()) fc_search ~fetch_engine:fc_fetch
      ~clock:(make_clock ()) ~now ()
  in
  let fc_app : Server.app =
    { app with config = fc_cfg; search = fc_search; fetch = Some fc_fetch; agent = Some fc_agent }
  in
  let fc_mcp = match Server.mcp_server fc_app with Ok s -> s | Error _ -> A.fail "fc mcp" in
  let fc_post path body =
    Server.handle_custom fc_app ~meth:"POST" ~path ~host:(Some "localhost") ~origin:None ~body
  in
  A.(check int) "search fail_closed 502" 502 (fc_post "/api/v1/search" {|{"query":"abc"}|}).status;
  A.(check int)
    "fetch fail_closed 502" 502 (fc_post "/api/v1/fetch" {|{"url":"https://e.test/a"}|}).status;
  A.(check int) "answer fail_closed 502" 502 (fc_post "/api/v1/answer" {|{"query":"abc"}|}).status;
  let fc_mcp_resp =
    dispatch_mcp fc_mcp
      {|{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"search","arguments":{"query":"abc"}}}|}
  in
  includes "mcp search fail_closed failed:" "failed: " (mcp_error_text fc_mcp_resp);
  (* Schema: additionalProperties=false and safety property present on all three tools *)
  let listed = dispatch_mcp mcp {|{"jsonrpc":"2.0","id":7,"method":"tools/list","params":{}}|} in
  let tools = match field "tools" (field "result" listed) with `List ts -> ts | _ -> [] in
  List.iter
    (fun tool ->
      let name = match field "name" tool with `String n -> n | _ -> "?" in
      let schema = field "inputSchema" tool in
      A.(check bool)
        (name ^ " additionalProperties=false")
        true
        (field "additionalProperties" schema = `Bool false);
      A.(check bool)
        (name ^ " has safety property") true
        (field "safety" (field "properties" schema) <> `Null))
    tools

let test_loopback_http_guard_end_to_end () =
  Eio_main.run @@ fun env ->
  Eio.Switch.run @@ fun sw ->
  let socket = Eio.Net.listen ~backlog:16 ~sw env#net (`Tcp (Eio.Net.Ipaddr.V4.loopback, 0)) in
  let port =
    match Eio.Net.listening_addr socket with `Tcp (_, p) -> p | _ -> A.fail "expected TCP addr"
  in
  let stop, resolve_stop = Eio.Promise.create () in
  let server =
    Cohttp_eio.Server.make
      ~callback:(fun _conn _req body ->
        let raw = Eio.Buf_read.(take_all (of_flow body ~max_size:131072)) in
        let resp_body = score_payload ~score_of:default_score_of raw in
        Cohttp_eio.Server.respond_string
          ~headers:(Http.Header.of_list [ ("content-type", "application/json") ])
          ~status:`OK ~body:resp_body ())
      ()
  in
  Eio.Fiber.fork ~sw (fun () -> Cohttp_eio.Server.run ~stop ~on_error:(fun _ -> ()) socket server);
  Fun.protect
    ~finally:(fun () -> Eio.Promise.resolve resolve_stop ())
    (fun () ->
      let endpoint = Printf.sprintf "http://127.0.0.1:%d" port in
      let scfg =
        make_safety_cfg ~default_mode:Config.Safety_quarantine ~endpoint:(Some endpoint) ()
      in
      let cfg = make_config ~safety:scfg () in
      let grant =
        match Factory.safety_net ~sw ~net:env#net ~mono_clock:env#mono_clock cfg with
        | Ok g -> g
        | Error m -> A.failf "safety_net: %s" m
      in
      let usage = mk_usage () in
      let safety =
        Safety.create scfg ~net:(Provider.Net.of_grant grant) ~usage ~clock:(make_clock ()) ()
      in
      let engine =
        Engine.Search.create cfg ~usage ~safety
          [
            ( "serper",
              make_provider ~name:"serper"
                [
                  make_hit ~snippet:"clean item" "Clean" "https://clean.test";
                  make_hit ~snippet:"HIGH_RISK injection" "Evil" "https://evil.test";
                ] );
          ]
          ~clock:(make_clock ()) ~now ()
      in
      (match Engine.Search.search engine (mk_query "loopback test") with
      | Ok r ->
          A.(check int) "loopback guard quarantined evil hit" 1 (List.length r.Model.results);
          A.(check string) "surviving title" "Clean" (List.hd r.Model.results).Model.title
      | Error _ -> A.fail "loopback quarantine search failed");
      let prom = Usage.to_prometheus usage in
      includes "loopback recorded quarantine counter"
        {|seekwright_safety_checks_total{tool="search",action="quarantine"} 1|} prom;
      includes "loopback recorded duration count"
        {|seekwright_safety_duration_ms_count{tool="search"} 1|} prom)

let () =
  A.run "safety-pipeline"
    [
      ( "search engine",
        [
          A.test_case "pre-dispatch refusal spends nothing" `Quick test_search_pre_dispatch_refusal;
          A.test_case "off/warn/quarantine/block and log_caps lockstep" `Quick
            test_search_modes_and_caps_lockstep;
          A.test_case "fallback spend preservation and fail_open/fail_closed" `Quick
            test_search_fallback_spend_and_fail_open_closed;
        ] );
      ( "fetch engine",
        [
          A.test_case "pre-dispatch refusal before resolve/parse_path/preflight" `Quick
            test_fetch_pre_dispatch_refusal;
          A.test_case "matches, image/past_end skip, quarantine, and cache/fallback spend" `Quick
            test_fetch_modes_matches_image_past_end_and_cache_spend;
        ] );
      ( "agent",
        [
          A.test_case "pre-dispatch refusal does zero work" `Quick test_agent_pre_dispatch_refusal;
          A.test_case "immediate abort on Search.Blocked and Fetch.Blocked" `Quick
            test_agent_immediate_abort_on_search_and_fetch_block;
          A.test_case "quarantined pages excluded, notices forwarded, all-quarantined aborts" `Quick
            test_agent_quarantine_excludes_pages_and_forwards_notices;
        ] );
      ( "server and loopback",
        [
          A.test_case "MCP and REST error status mapping and schemas" `Quick
            test_server_mcp_and_rest_status_mapping;
          A.test_case "loopback HTTP classifier through safety_net grant" `Quick
            test_loopback_http_guard_end_to_end;
        ] );
    ]
