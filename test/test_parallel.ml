(* Parallel: the billed REST half's request grammar and hand-composed notices, the
   result parser both halves share, and the anonymous hosted-MCP half.

   The REST half is driven through a fake {!Seekwright.Provider.Net.t} — the
   position the oracle's [httpx.MockTransport] holds — so nothing is dialed and
   the request that would have gone out is asserted on instead. The free half
   shares {!parse_results} with it, so the oracle tests its MCP surface without a
   session; here the session is scripted at the transport (the fixture is
   test_exa's), which pins the tool arguments where the client puts them rather
   than where the adapter builds them.

   [source_policy.after_date] is the one date this adapter computes, so the clock
   is injected and every date assertion names the instant it is true of — the
   oracle computes its window from the wall clock and pins no date at all. The
   day counts are fixed (30-day months, 365-day years) because recency is
   "published within the last {i n}", open-ended, with no upper bound to agree a
   calendar boundary with.

   The notices are hand-composed rather than the shared sentence, and that is the
   suite's main subject: [exclude_domains] is sent even where Parallel ignores it
   (the request stays an honest description) while the caller is told; [country]
   rides [location] and so draws no notice while [language] does; and the vendor's
   own [warnings] are echoed — the only third-party prose this adapter repeats.

   The wiring cases from that suite — which name builds under which config, and at
   what figure — belong to the registry and config suites: an adapter never
   decides whether it is enabled. *)

module Caps = Mcp_caps
module Model = Seekwright.Model
module Provider = Seekwright.Provider
module Parallel = Seekwright_providers.Parallel
module A = Alcotest
open Test_support
open Adapter_support

(* The instant every date assertion below is true of: 2023-11-14T22:13:20Z, the
   same frozen clock the differential uses. *)

let fixed_now = 1_700_000_000.

(* Copied from the oracle's suite, which captured it from the Search API: the
   [search_id] and [session_id] are the vendor's bookkeeping and never reach the
   caller, and the second record arrives with a null [title] and a null date. *)
let sample =
  {|{
  "search_id": "search_cad0a6d2dec046bd95ae900527d880e7",
  "results": [
    {
      "url": "https://docs.python.org/3/whatsnew/3.14.html",
      "title": "What's New In Python 3.14",
      "publish_date": "2025-10-07",
      "excerpts": [
        "Python 3.14 is the newest major release of the Python programming language.",
        "It contains many new features and optimizations."
      ]
    },
    {
      "url": "https://example.com/untitled",
      "title": null,
      "publish_date": null,
      "excerpts": ["A page Parallel could not name."]
    }
  ],
  "warnings": null,
  "session_id": "session_8a911eb27c7a4afaa20d0d9dc98d07c0"
}|}

let sample_json = json_object sample

(* The row's price rule lives in the factory, so the suite injects the billed half's published
   [$1.00/1k]: one request, whatever the preset or the count. *)
let dial ?(status = 200) ?(body = sample) ?image_cost_for ?text_chars ?mode () =
  let net, sent = answered ~status ~body in
  ( Parallel.make ~cost_for:(published_price 1.00) ?image_cost_for ?text_chars ?mode ~key:test_key
      ~now:(fun () -> fixed_now)
      ~net (),
    sent )

let search_of ?status ?body ?image_cost_for ?text_chars ?mode ?(query = query ()) () =
  let adapter, sent = dial ?status ?body ?image_cost_for ?text_chars ?mode () in
  drive adapter sent query

let field name json = Provider.Json.string_field name json

let nested path json =
  List.fold_left
    (fun acc key ->
      match acc with None -> None | Some value -> Some (Provider.Json.field key value))
    (Some json) path

let strings_of path json =
  match nested path json with
  | Some (`List items) ->
      Some (List.filter_map (fun item -> match item with `String s -> Some s | _ -> None) items)
  | _ -> None

let has_field name json =
  match Provider.Json.members json with Some fields -> List.mem_assoc name fields | None -> false

let parse ?(limit = 10) ?(text_chars = 2000) data = Parallel.parse_results data ~limit ~text_chars

let the_result_list_becomes_results () =
  let hits = parse sample_json in
  check_int "two records" 2 (List.length hits);
  check_string "the title" "What's New In Python 3.14" (hd "results" hits).result.title;
  check_string "the url" "https://docs.python.org/3/whatsnew/3.14.html"
    (hd "results" hits).result.url

let excerpts_join_into_the_text () =
  let text = Option.get (hd "results" (parse sample_json)).result.text in
  includes "the first excerpt" "newest major release" text;
  includes "the second excerpt" "new features and optimizations" text;
  (* Joined verbatim, so the seam is exactly what the probe data holds. *)
  includes "the seam between them" "language. It contains" text

let the_limit_slices_the_result_list () =
  check_int "one record" 1 (List.length (parse ~limit:1 sample_json))

let the_cap_bites_and_says_so () =
  let capped =
    parse ~text_chars:40
      (`Assoc
         [
           ( "results",
             `List
               [
                 `Assoc
                   [
                     ("url", `String "https://x.example/");
                     ("title", `String "T");
                     ( "excerpts",
                       `List
                         [
                           `String "A first excerpt that runs on.";
                           `String "and a second one that keeps going.";
                         ] );
                   ];
               ] );
         ])
  in
  let hit = hd "results" capped in
  check_bool "one ellipsis, one cap" true (String.length (Option.get hit.result.text) <= 41);
  A.(check (option bool) "the flag rides" (Some true) hit.result.text_truncated);
  A.(
    check (option bool) "a short extract is not flagged" None
      (hd "results" (parse ~text_chars:2000 sample_json)).result.text_truncated)

let a_date_passes_through_and_is_never_invented () =
  let hits = parse sample_json in
  check_opt_string "the vendor's date, verbatim" (Some "2025-10-07")
    (hd "results" hits).result.published_date;
  check_opt_string "a null date stays absent" None (nth "results" 1 hits).result.published_date

let a_null_title_falls_back_to_the_url () =
  check_string "the url titles the record" "https://example.com/untitled"
    (nth "results" 1 (parse sample_json)).result.title

let a_content_backend_never_fills_a_snippet () =
  let hits = parse sample_json in
  check_bool "no snippet on any record" true
    (List.for_all (fun (hit : Provider.hit) -> hit.result.snippet = None) hits)

let a_record_without_a_url_is_dropped () =
  let no_url = `Assoc [ ("title", `String "No url"); ("excerpts", `List [ `String "x" ]) ] in
  check_int "a title and excerpts do not make a result" 0
    (List.length (parse (`Assoc [ ("results", `List [ no_url ]) ])))

let a_record_that_is_not_an_object_is_skipped () =
  let usable = `Assoc [ ("url", `String "https://a.example"); ("excerpts", `List []) ] in
  check_int "the string is dropped, the object survives" 1
    (List.length (parse (`Assoc [ ("results", `List [ `String "nonsense"; usable ]) ])))

let a_missing_result_list_is_empty_not_an_error () =
  check_int "results is null" 0 (List.length (parse (`Assoc [ ("results", `Null) ])));
  check_int "results is absent" 0 (List.length (parse (`Assoc [])))

(* A JSON array or scalar is not a result set: the REST half reads [resp.json()]
   and the MCP half reads a text block, and either can arrive as anything the
   upstream decided. *)
let a_document_that_is_not_an_object_is_empty_not_an_error () =
  check_int "an array" 0 (List.length (parse (`List [ `Int 1; `Int 2; `Int 3 ])));
  check_int "a scalar" 0 (List.length (parse (`String "not a result set")))

let post_with_the_key_header_and_a_body () =
  let _outcome, request = search_of ~query:(query ~text:"python 3.14" ~max_results:3 ()) () in
  check_bool "the method" true (request.Caps.Authority.Net.meth = `POST);
  check_string "the endpoint" (Uri.to_string Parallel.endpoint)
    (Uri.to_string request.Caps.Authority.Net.uri);
  check_string "the credential rides x-api-key" "test-key"
    (Option.get (List.assoc_opt "x-api-key" request.Caps.Authority.Net.headers));
  let body = body_of request in
  check_strings "one query, verbatim" [ "python 3.14" ]
    (Option.get (strings_of [ "search_queries" ] body));
  check_string "the preset" "fast" (Option.get (field "mode" body));
  check_int "the count reaches advanced_settings" 3
    (match Provider.Json.field "max_results" (Option.get (nested [ "advanced_settings" ] body)) with
    | `Int n -> n
    | _ -> 0)

let the_key_never_rides_the_url () =
  let _outcome, request = search_of () in
  excludes "the URI names no key" test_key (Uri.to_string request.Caps.Authority.Net.uri);
  check_bool "and no query parameters" true (Uri.query request.Caps.Authority.Net.uri = [])

let the_preset_is_the_operators () =
  (* [mode] decides the price, so it is config and never a tool parameter. *)
  let _outcome, request = search_of ~mode:"advanced" () in
  check_string "advanced reaches the wire" "advanced" (Option.get (field "mode" (body_of request)))

let domains_go_to_source_policy_and_the_query_stays_verbatim () =
  let _outcome, request =
    search_of
      ~query:
        (query ~text:"wal mode" ~include_domains:[ "sqlite.org" ]
           ~exclude_domains:[ "spam.example" ] ())
      ()
  in
  let body = body_of request in
  let policy = Option.get (nested [ "advanced_settings"; "source_policy" ] body) in
  check_strings "include_domains" [ "sqlite.org" ]
    (Option.get (strings_of [ "include_domains" ] policy));
  check_strings "exclude_domains" [ "spam.example" ]
    (Option.get (strings_of [ "exclude_domains" ] policy));
  (* A native filter: the query is never folded into [site:] operators. *)
  check_strings "the query" [ "wal mode" ] (Option.get (strings_of [ "search_queries" ] body))

let recency_sets_after_date_at_the_injected_clock () =
  List.iter
    (fun (period, date, word) ->
      let _outcome, request = search_of ~query:(query ~recency:period ()) () in
      let policy = Option.get (nested [ "advanced_settings"; "source_policy" ] (body_of request)) in
      check_string
        (Printf.sprintf "%s sets after_date" word)
        date
        (Option.get (field "after_date" policy)))
    [
      (Model.Day, "2023-11-13", "day");
      (Model.Week, "2023-11-07", "week");
      (Model.Month, "2023-10-15", "month");
      (Model.Year, "2022-11-14", "year");
    ];
  check_int "a month is thirty days whatever the month" 30 (Parallel.recency_days Model.Month)

let country_sets_location () =
  let _outcome, request = search_of ~query:(query ~country:"de" ()) () in
  check_string "location is the vendor's own field" "de"
    (Option.get (field "location" (Option.get (nested [ "advanced_settings" ] (body_of request)))))

let an_unasked_filter_leaves_the_policy_out_entirely () =
  let _outcome, request = search_of () in
  let advanced = Option.get (nested [ "advanced_settings" ] (body_of request)) in
  check_bool "no source_policy" false (has_field "source_policy" advanced);
  check_bool "no location" false (has_field "location" advanced);
  check_int "only the count" 1 (List.length (Option.get (Provider.Json.members advanced)))

let exclude_is_sent_and_its_ignoring_is_noticed () =
  (* Sent verbatim even though Parallel ignores it while [include_domains] is
     set — the request stays an honest description of what was asked — and the
     caller is told rather than left believing it applied. *)
  let outcome, request =
    search_of
      ~query:(query ~include_domains:[ "python.org" ] ~exclude_domains:[ "spam.example" ] ())
      ()
  in
  let policy = Option.get (nested [ "advanced_settings"; "source_policy" ] (body_of request)) in
  check_strings "the filter still went out" [ "spam.example" ]
    (Option.get (strings_of [ "exclude_domains" ] policy));
  check_string "and the drop is named in the shared report's words, naming both fields"
    "cannot filter by exclude_domains while include_domains is set; that constraint was ignored"
    (Option.get outcome.notice)

let language_is_noticed_while_country_is_honoured () =
  (* The finer reason the shared bucket sentence cannot state: [country] rides
     [location], so no geo token belongs in the notice, while [language] has no
     parameter behind it. *)
  let outcome, request = search_of ~query:(query ~country:"de" ~language:"de" ()) () in
  check_string "the country applied" "de"
    (Option.get (field "location" (Option.get (nested [ "advanced_settings" ] (body_of request)))));
  includes "the language did not" "cannot filter by language" (Option.get outcome.notice);
  excludes "and the honoured half is not named" "country"
    (String.lowercase_ascii (Option.get outcome.notice))

let safe_search_is_noticed_at_both_values () =
  List.iter
    (fun value ->
      let outcome, _request = search_of ~query:(query ~safe_search:value ()) () in
      check_string "the safe-search sentence"
        "cannot filter by safe-search; that constraint was ignored" (Option.get outcome.notice))
    [ true; false ]

let a_fully_honoured_query_carries_no_notice () =
  let outcome, _request =
    search_of
      ~query:(query ~include_domains:[ "python.org" ] ~country:"de" ~recency:Model.Week ())
      ()
  in
  check_opt_string "every constraint applied, so nothing is said" None outcome.notice

let upstream_warnings_are_echoed () =
  (* The vendor's own words, read once and repeated: the only third-party prose
     this adapter puts in front of a model. *)
  let warned =
    {|{
  "results": [{"url": "https://example.com/a", "excerpts": ["x"]}],
  "warnings": [{"type": "quality", "message": "thin index"}]
}|}
  in
  let outcome, _request = search_of ~body:warned () in
  check_string "the warning rides through" "upstream warnings: thin index"
    (Option.get outcome.notice)

let the_notices_compose_in_the_vendors_order () =
  let warned =
    {|{
  "results": [],
  "warnings": [{"type": "quality", "message": "thin index"}, {"type": "coverage", "message": "no dates"}]
}|}
  in
  let outcome, _request =
    search_of ~body:warned ~query:(query ~language:"de" ~safe_search:true ()) ()
  in
  check_string "each half named once, in the order the adapter composes them"
    "cannot filter by language; that constraint was ignored; cannot filter by safe-search; that \
     constraint was ignored; upstream warnings: thin index; no dates"
    (Option.get outcome.notice)

(* The rows every HTTP adapter owes are pinned once for all of them by
   test_provider_contract.ml. What stays here is this adapter's quota pair —
   [parallel] answers both the payment status and the rate limit with one
   sentence — and the leak regression for the place its key actually rides. *)

let payment_and_rate_limit_are_one_quota_row () =
  List.iter
    (fun status ->
      let adapter, _sent = dial ~status ~body:{|{}|} () in
      match Provider.search adapter (query ()) with
      | Ok _ -> A.failf "HTTP %d was accepted" status
      | Error failure ->
          check_string
            (Printf.sprintf "HTTP %d says what ran out" status)
            "rate limited or out of credits" failure.message;
          check_bool "and it is quota" true (failure.kind = Provider.Quota))
    [ 402; 429 ]

let a_network_failure_does_not_echo_the_request () =
  let adapter =
    Parallel.make ~cost_for:(published_price 1.00) ~key:test_key
      ~now:(fun () -> fixed_now)
      ~net:(refusing Caps.Error.Denied ~message:"connection refused to x-api-key: test-key")
      ()
  in
  match Provider.search adapter (query ()) with
  | Ok _ -> A.failf "a refused grant was accepted"
  | Error failure ->
      check_string "the house row" "network error" failure.message;
      excludes "no echo of the header that holds the key" test_key (Provider.render_error failure)

let the_result_carries_the_flat_figure () =
  let outcome, _request = search_of ~query:(query ~max_results:5 ()) () in
  check_string "named by the adapter that served it" "parallel" outcome.provider;
  check_opt_number "one call, not five" (Some 0.001) outcome.cost_usd

let the_endpoints_are_the_two_halves () =
  check_string "the billed REST endpoint" "https://api.parallel.ai/v1/search"
    (Uri.to_string Parallel.endpoint);
  check_string "the billed REST image endpoint" "https://api.parallel.ai/v1/images/search"
    (Uri.to_string Parallel.images_endpoint);
  check_string "the free half's hosted MCP" "https://mcp.parallel.ai/mcp"
    (Uri.to_string Parallel.mcp_uri);
  check_string "and its web tool" "web_search" Parallel.mcp_tool;
  check_string "and its image tool" "image_search" Parallel.mcp_image_tool

(* The scripted MCP endpoint: the handshake answered, then one tool reply. Same
   shape as test_exa's fixture; the free half has no credential to tell apart, so
   its queue is the anonymous one. The tool name and [arguments] of each
   [tools/call] are recorded, which is where the tool surface gets pinned. *)
let calls = ref []
let called_tools = ref []

let mcp_endpoint ?structured_content ~text () =
  let net =
    {
      Provider.Net.request =
        (fun (request : Caps.Authority.Net.request) ->
          match request.Caps.Authority.Net.body with
          | None -> Ok { Caps.Authority.Net.status = 204; headers = []; body = "" }
          | Some raw -> (
              let message = Yojson.Safe.from_string raw in
              let id = match Provider.Json.field "id" message with `Int id -> id | _ -> 0 in
              let reply body =
                Ok
                  {
                    Caps.Authority.Net.status = 200;
                    headers = [ ("content-type", "application/json") ];
                    body;
                  }
              in
              match Provider.Json.string_field "method" message with
              | Some "initialize" ->
                  reply
                    (Yojson.Safe.to_string
                       (`Assoc
                          [
                            ("jsonrpc", `String "2.0");
                            ("id", `Int id);
                            ( "result",
                              `Assoc
                                [
                                  ("protocolVersion", `String "2025-06-18");
                                  ("capabilities", `Assoc []);
                                  ( "serverInfo",
                                    `Assoc [ ("name", `String "fixture"); ("version", `String "0") ]
                                  );
                                ] );
                          ]))
              | Some "notifications/initialized" ->
                  Ok { Caps.Authority.Net.status = 202; headers = []; body = "" }
              | Some "tools/call" ->
                  let params = Provider.Json.field "params" message in
                  let tool_name =
                    Option.value ~default:"" (Provider.Json.string_field "name" params)
                  in
                  let arguments = Provider.Json.field "arguments" params in
                  let result_fields =
                    [
                      ( "content",
                        `List [ `Assoc [ ("type", `String "text"); ("text", `String text) ] ] );
                      ("isError", `Bool false);
                    ]
                    @
                    match structured_content with
                    | Some sc -> [ ("structuredContent", sc) ]
                    | None -> []
                  in
                  let envelope =
                    Yojson.Safe.to_string
                      (`Assoc
                         [
                           ("jsonrpc", `String "2.0");
                           ("id", `Int id);
                           ("result", `Assoc result_fields);
                         ])
                  in
                  called_tools := tool_name :: !called_tools;
                  calls := (arguments, request) :: !calls;
                  reply envelope
              | _ -> Ok { Caps.Authority.Net.status = 202; headers = []; body = "" }));
    }
  in
  net

let free_half ?(cost_for = published_price 0.0) ?structured_content text =
  calls := [];
  called_tools := [];
  let net = mcp_endpoint ?structured_content ~text () in
  Parallel.make_mcp ~cost_for ~name:"parallel:free" ~uri:Parallel.mcp_uri ~net ()

let the_free_half_asks_its_tool_with_the_query_twice () =
  (* [web_search] requires an [objective] and at least one [search_queries]
     entry; the caller gives one string and there is no second to derive, so it
     serves as both. *)
  let session = free_half sample in
  let outcome =
    match Provider.search session.Provider.adapter (query ~text:"rust async" ()) with
    | Ok outcome -> outcome
    | Error failure -> A.failf "the free half failed: %s" (Provider.render_error failure)
  in
  let arguments, (_ : Caps.Authority.Net.request) = hd "the tool call" !calls in
  check_string "the objective" "rust async" (Option.get (field "objective" arguments));
  check_strings "and the queries" [ "rust async" ]
    (Option.get (strings_of [ "search_queries" ] arguments));
  check_int "the shared parser read the text block" 2 (List.length outcome.results);
  check_string "titled by the url where the title was null" "https://example.com/untitled"
    (nth "results" 1 outcome.results).result.title;
  check_opt_number "and the free half reports the price it was handed" (Some 0.0) outcome.cost_usd

let the_free_half_reports_a_malformed_text_block () =
  let session = free_half "not json" in
  match Provider.search session.Provider.adapter (query ()) with
  | Ok _ -> A.failf "a text block that is not JSON was accepted"
  | Error failure ->
      includes "the same sentence the REST half uses" "malformed JSON" failure.message

let the_free_half_notices_a_filter_it_cannot_reach () =
  (* The tool arguments are [objective] and [search_queries]: no filter field at
     all, so the shared sentence covers it. *)
  let session = free_half sample in
  let outcome =
    match Provider.search session.Provider.adapter (query ~country:"de" ()) with
    | Ok outcome -> outcome
    | Error failure -> A.failf "the free half failed: %s" (Provider.render_error failure)
  in
  check_string "the joined geo bucket"
    "cannot filter by country/language; that constraint was ignored" (Option.get outcome.notice)

let the_free_half_owns_a_session () =
  let session = free_half sample in
  check_bool "warmup handshakes it" true (session.Provider.warmup ());
  Provider.aclose session.Provider.adapter

let free_half_web_falls_back_to_text_when_structured_lacks_results () =
  let structured = `Assoc [ ("search_id", `String "search_meta_only") ] in
  let session = free_half ~structured_content:structured sample in
  let outcome =
    match Provider.search session.Provider.adapter (query ~text:"rust async" ()) with
    | Ok outcome -> outcome
    | Error failure -> A.failf "parallel:free web search failed: %s" (Provider.render_error failure)
  in
  check_int "text block results preserved" 2 (List.length outcome.results);
  check_string "first result url" "https://docs.python.org/3/whatsnew/3.14.html"
    (hd "results" outcome.results).result.url

let image_sample =
  {|{
  "search_id": "search_img_1",
  "session_id": "session_img_1",
  "results": [
    {
      "title": "OCaml Logo",
      "image_url": "https://cdn.example.com/ocaml.png",
      "source_page_url": "https://ocaml.org/logo",
      "thumbnail_url": "https://thumbs.example.com/ocaml.png",
      "width": 700,
      "height": 193,
      "source": "ocaml.org"
    },
    {
      "title": "",
      "image_url": "https://cdn.example.com/nested.jpg",
      "url": "https://example.org/fallback-page",
      "dimensions": {"width": 1280, "height": 720}
    },
    {
      "image_url": "https://cdn.example.com/no-page.webp",
      "source_page_url": "javascript:alert(1)",
      "thumbnail_url": "ftp://bad.example/thumb.jpg",
      "width": 800,
      "dimensions": {"width": 640, "height": 480}
    },
    {
      "image_url": "https://cdn.example.com/partial-nomix.jpg",
      "width": 800,
      "dimensions": {"height": 600}
    },
    {
      "title": "Invalid image url",
      "image_url": "javascript:alert(1)"
    }
  ],
  "warnings": null
}|}

let image_supports_flag () =
  let adapter, _ = dial () in
  check_bool "REST adapter supports images" true (Provider.supports_images adapter);
  let session = free_half image_sample in
  check_bool "MCP adapter supports images" true (Provider.supports_images session.Provider.adapter)

let image_request_modes_and_source_policy () =
  let outcome_fast, req_fast =
    search_of ~body:image_sample ~mode:"fast"
      ~query:
        (query ~search_type:Model.Image ~text:"ocaml logo" ~max_results:4
           ~include_domains:[ "ocaml.org" ] ~exclude_domains:[ "spam.example" ] ())
      ()
  in
  check_bool "POST method" true (req_fast.Caps.Authority.Net.meth = `POST);
  check_string "images endpoint" "https://api.parallel.ai/v1/images/search"
    (Uri.to_string req_fast.Caps.Authority.Net.uri);
  check_opt_string "x-api-key header" (Some test_key)
    (List.assoc_opt "x-api-key" req_fast.Caps.Authority.Net.headers);
  let body_fast = body_of req_fast in
  check_strings "search_queries" [ "ocaml logo" ]
    (Option.get (strings_of [ "search_queries" ] body_fast));
  check_opt_string "explicit fast mode" (Some "fast") (field "mode" body_fast);
  check_opt_int "top-level max_results" (Some 4) (Provider.Json.int_field "max_results" body_fast);
  check_bool "no advanced_settings on image request" false (has_field "advanced_settings" body_fast);
  let policy = Option.get (nested [ "source_policy" ] body_fast) in
  check_strings "include_domains" [ "ocaml.org" ]
    (Option.get (strings_of [ "include_domains" ] policy));
  check_strings "exclude_domains" [ "spam.example" ]
    (Option.get (strings_of [ "exclude_domains" ] policy));
  check_opt_string "exclude_domains drop notice"
    (Some
       "cannot filter by exclude_domains while include_domains is set; that constraint was ignored")
    outcome_fast.notice;
  let outcome_adv, req_adv =
    search_of ~body:image_sample ~mode:"advanced"
      ~query:(query ~search_type:Model.Image ~text:"ocaml logo" ~max_results:2 ())
      ()
  in
  let body_adv = body_of req_adv in
  check_opt_string "explicit advanced mode" (Some "advanced") (field "mode" body_adv);
  check_bool "source_policy omitted when domains empty" false (has_field "source_policy" body_adv);
  check_opt_string "no notice on clean advanced image query" None outcome_adv.notice;
  let outcome_preset, req_preset =
    search_of ~body:image_sample ~mode:"one-shot"
      ~query:(query ~search_type:Model.Image ~text:"ocaml logo" ())
      ()
  in
  check_opt_string "web-only preset falls back to explicit fast mode" (Some "fast")
    (field "mode" (body_of req_preset));
  check_opt_string "mode fallback notice appended" (Some "parallel image search ran in fast mode")
    outcome_preset.notice

let image_pricing_uses_image_cost_for () =
  let web_outcome, _ =
    search_of ~body:sample ~image_cost_for:(published_price 5.00)
      ~query:(query ~search_type:Model.Web ~max_results:5 ())
      ()
  in
  let img_outcome, _ =
    search_of ~body:image_sample ~image_cost_for:(published_price 5.00)
      ~query:(query ~search_type:Model.Image ~max_results:5 ())
      ()
  in
  check_opt_number "web uses cost_for" (Some 0.001) web_outcome.cost_usd;
  check_opt_number "image uses image_cost_for" (Some 0.005) img_outcome.cost_usd

let image_notices_constraints_warnings_and_mode_fallback () =
  let warned =
    {|{
  "results": [{"image_url": "https://cdn.example.com/a.jpg", "title": "A"}],
  "warnings": [{"type": "quality", "message": "narrow image index"}]
}|}
  in
  let outcome, _ =
    search_of ~body:warned ~mode:"one-shot"
      ~query:
        (query ~search_type:Model.Image ~include_domains:[ "example.com" ] ~recency:Model.Week
           ~country:"de" ~language:"de" ~safe_search:true ())
      ()
  in
  check_opt_string "all image notices composed"
    (Some
       "cannot filter by dates or country or language or safe-search; that constraint was ignored; \
        upstream warnings: narrow image index; parallel image search ran in fast mode")
    outcome.notice

let image_parsing_fields_and_dimensions () =
  let hits = Parallel.parse_image_results (json_object image_sample) ~limit:10 in
  check_int "four valid image records (invalid image_url dropped)" 4 (List.length hits);
  let h0 = (nth "results" 0 hits).result in
  check_string "title" "OCaml Logo" h0.title;
  check_string "source_page_url as url" "https://ocaml.org/logo" h0.url;
  check_opt_string "image_url" (Some "https://cdn.example.com/ocaml.png") h0.image_url;
  check_opt_string "thumbnail_url" (Some "https://thumbs.example.com/ocaml.png") h0.thumbnail_url;
  check_opt_int "top-level width" (Some 700) h0.width;
  check_opt_int "top-level height" (Some 193) h0.height;
  check_opt_string "source" (Some "ocaml.org") h0.source;
  let h1 = (nth "results" 1 hits).result in
  check_string "url falls back from absent source_page_url to url"
    "https://example.org/fallback-page" h1.url;
  check_string "empty title falls back to url" "https://example.org/fallback-page" h1.title;
  check_opt_int "nested dimensions.width" (Some 1280) h1.width;
  check_opt_int "nested dimensions.height" (Some 720) h1.height;
  let h2 = (nth "results" 2 hits).result in
  check_string "invalid source_page_url falls back to image_url"
    "https://cdn.example.com/no-page.webp" h2.url;
  check_opt_string "invalid thumbnail_url dropped" None h2.thumbnail_url;
  check_opt_int "partial top-level prefers complete nested width" (Some 640) h2.width;
  check_opt_int "partial top-level prefers complete nested height" (Some 480) h2.height;
  let h3 = (nth "results" 3 hits).result in
  check_opt_int "partial top-level kept without cross-source mixing (width)" (Some 800) h3.width;
  check_opt_int "nested height not mixed into partial top-level" None h3.height;
  check_int "non-object image payload is empty" 0
    (List.length (Parallel.parse_image_results (`List [ `Int 1 ]) ~limit:5))

let free_half_image_search_and_structured_content () =
  let structured = json_object image_sample in
  let session = free_half ~structured_content:structured "not json text ignored when structured" in
  let outcome =
    match
      Provider.search session.Provider.adapter
        (query ~search_type:Model.Image ~text:"ocaml logo" ~max_results:2 ~country:"de" ())
    with
    | Ok outcome -> outcome
    | Error failure ->
        A.failf "parallel:free image search failed: %s" (Provider.render_error failure)
  in
  check_string "called image_search tool" "image_search" (hd "called tools" !called_tools);
  let arguments, _ = hd "the tool call" !calls in
  check_opt_string "objective" (Some "ocaml logo") (field "objective" arguments);
  check_strings "search_queries" [ "ocaml logo" ]
    (Option.get (strings_of [ "search_queries" ] arguments));
  check_opt_string "explicit fast mode" (Some "fast") (field "mode" arguments);
  check_int "limit applied to structuredContent" 2 (List.length outcome.results);
  check_opt_string "first image_url" (Some "https://cdn.example.com/ocaml.png")
    (hd "results" outcome.results).result.image_url;
  check_opt_number "free cost" (Some 0.0) outcome.cost_usd;
  check_opt_string "ignored constraints noticed"
    (Some "cannot filter by country/language; that constraint was ignored") outcome.notice

let () =
  A.(
    run "seekwright/parallel"
      [
        ( "the parser both halves share",
          [
            test_case "the result list becomes results" `Quick the_result_list_becomes_results;
            test_case "excerpts join into the text" `Quick excerpts_join_into_the_text;
            test_case "the limit slices the result list" `Quick the_limit_slices_the_result_list;
            test_case "the cap bites and says so" `Quick the_cap_bites_and_says_so;
            test_case "a date passes through and is never invented" `Quick
              a_date_passes_through_and_is_never_invented;
            test_case "a null title falls back to the url" `Quick a_null_title_falls_back_to_the_url;
            test_case "a content backend never fills a snippet" `Quick
              a_content_backend_never_fills_a_snippet;
            test_case "a record without a url is dropped" `Quick a_record_without_a_url_is_dropped;
            test_case "a record that is not an object is skipped" `Quick
              a_record_that_is_not_an_object_is_skipped;
            test_case "a missing result list is empty, not an error" `Quick
              a_missing_result_list_is_empty_not_an_error;
            test_case "a document that is not an object is empty, not an error" `Quick
              a_document_that_is_not_an_object_is_empty_not_an_error;
          ] );
        ( "the REST request",
          [
            test_case "POST with the key header and a body" `Quick
              post_with_the_key_header_and_a_body;
            test_case "the key never rides the URL" `Quick the_key_never_rides_the_url;
            test_case "the preset is the operator's" `Quick the_preset_is_the_operators;
            test_case "domains go to source_policy, the query stays verbatim" `Quick
              domains_go_to_source_policy_and_the_query_stays_verbatim;
            test_case "recency sets after_date at the injected clock" `Quick
              recency_sets_after_date_at_the_injected_clock;
            test_case "country sets location" `Quick country_sets_location;
            test_case "an unasked filter leaves the policy out entirely" `Quick
              an_unasked_filter_leaves_the_policy_out_entirely;
          ] );
        ( "the hand-composed notices",
          [
            test_case "exclude is sent and its ignoring is noticed" `Quick
              exclude_is_sent_and_its_ignoring_is_noticed;
            test_case "language is noticed while country is honoured" `Quick
              language_is_noticed_while_country_is_honoured;
            test_case "safe-search is noticed at both values" `Quick
              safe_search_is_noticed_at_both_values;
            test_case "a fully honoured query carries no notice" `Quick
              a_fully_honoured_query_carries_no_notice;
            test_case "upstream warnings are echoed" `Quick upstream_warnings_are_echoed;
            test_case "the notices compose in the vendors order" `Quick
              the_notices_compose_in_the_vendors_order;
          ] );
        ( "the failures this adapter owns",
          [
            test_case "payment and rate limit are one quota row" `Quick
              payment_and_rate_limit_are_one_quota_row;
            test_case "a network failure does not echo the request" `Quick
              a_network_failure_does_not_echo_the_request;
          ] );
        ( "cost and endpoints",
          [
            test_case "the result carries the flat figure" `Quick the_result_carries_the_flat_figure;
            test_case "the endpoints are the two halves" `Quick the_endpoints_are_the_two_halves;
          ] );
        ( "the free half",
          [
            test_case "its tool is asked with the query twice" `Quick
              the_free_half_asks_its_tool_with_the_query_twice;
            test_case "it reports a malformed text block" `Quick
              the_free_half_reports_a_malformed_text_block;
            test_case "it notices a filter it cannot reach" `Quick
              the_free_half_notices_a_filter_it_cannot_reach;
            test_case "it owns a session" `Quick the_free_half_owns_a_session;
            test_case "web search falls back to text when structuredContent lacks results" `Quick
              free_half_web_falls_back_to_text_when_structured_lacks_results;
            test_case "image search uses image_search tool and structuredContent" `Quick
              free_half_image_search_and_structured_content;
          ] );
        ( "image search",
          [
            test_case "supports_images is true on REST and MCP halves" `Quick image_supports_flag;
            test_case "image request sends explicit mode and source_policy" `Quick
              image_request_modes_and_source_policy;
            test_case "image pricing uses image_cost_for" `Quick image_pricing_uses_image_cost_for;
            test_case "image notices compose constraints, warnings, and mode fallback" `Quick
              image_notices_constraints_warnings_and_mode_fallback;
            test_case "image parsing handles fallbacks and complete dimension pairs" `Quick
              image_parsing_fields_and_dimensions;
          ] );
      ])
