module Caps = Mcp_caps
module Utf8 = Seekwright_text.Utf8

let ( let* ) = Result.bind

type log = Log.log

let quiet : log = fun _level _event _fields -> ()

type mode = Config.safety_mode = Safety_off | Safety_warn | Safety_quarantine | Safety_block

type on_error = Config.safety_on_error = Fail_open | Fail_closed

type error_kind =
  | Timeout
  | Network
  | Auth
  | Http_status of int
  | Malformed_json
  | Request_too_large

type error = { kind : error_kind; message : string }

let show_error_kind = function
  | Timeout -> "timeout"
  | Network -> "network"
  | Auth -> "auth"
  | Http_status _ -> "http_status"
  | Malformed_json -> "malformed_json"
  | Request_too_large -> "request_too_large"

type probe_outcome = Healthy | Auth_rejected | Unhealthy | Unreachable

let show_probe_outcome = function
  | Healthy -> "healthy"
  | Auth_rejected -> "auth_rejected"
  | Unhealthy -> "unhealthy"
  | Unreachable -> "unreachable"

type verdict = Clean | Warn | High_risk

let show_verdict = function Clean -> "clean" | Warn -> "warn" | High_risk -> "high_risk"

let verdict_rank = function Clean -> 0 | Warn -> 1 | High_risk -> 2

let classify_score ~warn_threshold ~block_threshold score =
  (* Check block_threshold first so equal thresholds classify boundary scores as High_risk. *)
  if score >= block_threshold then High_risk else if score >= warn_threshold then Warn else Clean

let aggregate_scores scores =
  List.fold_left (fun acc s -> if Float.is_finite s && s > acc then s else acc) 0.0 scores

let mode_rank = function
  | Safety_off -> 0
  | Safety_warn -> 1
  | Safety_quarantine -> 2
  | Safety_block -> 3

let resolve_mode (config : Config.safety_config) requested =
  if not config.enabled then
    match requested with
    | None | Some Safety_off -> Ok Safety_off
    | Some m ->
        Error
          (Printf.sprintf "safety screening is disabled in server config; cannot honor safety=%S"
             (Config.show_safety_mode m))
  else
    match requested with
    | None -> Ok config.default_mode
    | Some req ->
        if mode_rank req >= mode_rank config.default_mode || config.allow_caller_downgrade then
          Ok req
        else
          Error
            (Printf.sprintf
               "safety downgrade to %S is not allowed by server config (minimum mode is %S)"
               (Config.show_safety_mode req)
               (Config.show_safety_mode config.default_mode))

type t = {
  config : Config.safety_config;
  net : Provider.Net.t;
  api_key : string option;
  usage : Usage.t option;
  log : log;
  clock : unit -> float;
}

let normalize_key = function Some k when k <> "" -> Some k | _ -> None

let create config ~net ?api_key ?usage ?(log = quiet) ~clock () =
  { config; net; api_key = normalize_key api_key; usage; log; clock }

let resolve_for_call ~safety config requested =
  let* mode = resolve_mode config requested in
  match (mode, safety) with
  | Safety_off, _ -> Ok Safety_off
  | _, Some _ -> Ok mode
  | _, None -> Error "safety screening is enabled but no safety screener is configured"

type chunk = { index : int; start_cp : int; end_cp : int; text : string }

type chunked = { chunks : chunk list; total_codepoints : int; skipped_codepoints : int }

let slice_codepoints text (cps : Utf8.codepoint array) start_cp end_cp =
  if start_cp >= end_cp then ""
  else
    let b_start = cps.(start_cp).idx in
    let last = cps.(end_cp - 1) in
    let b_end = last.idx + last.width in
    String.sub text b_start (b_end - b_start)

let uncovered_codepoints total_cp intervals =
  let covered, _ =
    List.fold_left
      (fun (cov, cur_end) (s, e) ->
        let s' = max s cur_end in
        if e > s' then (cov + (e - s'), e) else (cov, cur_end))
      (0, 0) intervals
  in
  total_cp - covered

let take_n n xs =
  let rec go acc k = function
    | _ when k <= 0 -> List.rev acc
    | [] -> List.rev acc
    | x :: rest -> go (x :: acc) (k - 1) rest
  in
  go [] n xs

let take_last n xs =
  let len = List.length xs in
  if n >= len then xs
  else
    let rec drop k = function ys when k <= 0 -> ys | [] -> [] | _ :: rest -> drop (k - 1) rest in
    drop (len - n) xs

let chunk_text ~chunk_chars ~overlap ~max_chunks text =
  let chunk_chars = max 1 chunk_chars in
  let overlap = max 0 (min overlap (chunk_chars - 1)) in
  let max_chunks = max 1 max_chunks in
  let cps = Array.of_list (Utf8.codepoints text) in
  let total_cp = Array.length cps in
  if total_cp = 0 then { chunks = []; total_codepoints = 0; skipped_codepoints = 0 }
  else
    let step = chunk_chars - overlap in
    let rec build_windows acc start_cp =
      let end_cp = min (start_cp + chunk_chars) total_cp in
      let acc = (start_cp, end_cp) :: acc in
      if end_cp >= total_cp then List.rev acc else build_windows acc (start_cp + step)
    in
    let windows = build_windows [] 0 in
    let selected =
      if List.length windows <= max_chunks then windows
      else if max_chunks = 1 then take_n 1 windows
      else if max_chunks = 2 then take_n 1 windows @ take_last 1 windows
      else take_n (max_chunks - 2) windows @ take_last 2 windows
    in
    let skipped_codepoints = uncovered_codepoints total_cp selected in
    let chunks =
      List.mapi
        (fun index (start_cp, end_cp) ->
          { index; start_cp; end_cp; text = slice_codepoints text cps start_cp end_cp })
        selected
    in
    { chunks; total_codepoints = total_cp; skipped_codepoints }

type classify_item = { id : string; text : string; role : string }

type packed_batch = { items : classify_item list; body : string }

let default_batch_byte_budget = Caps.Policy.max_request_bytes - 1024

let item_to_yojson (item : classify_item) : Yojson.Safe.t =
  `Assoc [ ("id", `String item.id); ("text", `String item.text); ("role", `String item.role) ]

let encode_batch_request ~model (items : classify_item list) : Yojson.Safe.t =
  (* Unset [model] is omitted rather than serialized as null. *)
  let fields = [ ("items", `List (List.map item_to_yojson items)) ] in
  let fields =
    match model with Some m when m <> "" -> ("model", `String m) :: fields | _ -> fields
  in
  `Assoc fields

let encoded_item_bytes item = String.length (Yojson.Safe.to_string (item_to_yojson item))

let budget_error message = Error { kind = Request_too_large; message }

let split_oversized_item ~max_item_bytes (item : classify_item) : (classify_item list, error) result
    =
  let cps = Array.of_list (Utf8.codepoints item.text) in
  let n = Array.length cps in
  if n = 0 then
    if encoded_item_bytes item <= max_item_bytes then Ok [ item ]
    else budget_error "safety item metadata exceeds batch byte budget"
  else
    let fits start_cp end_cp =
      encoded_item_bytes { item with text = slice_codepoints item.text cps start_cp end_cp }
      <= max_item_bytes
    in
    let rec go acc pos =
      if pos >= n then Ok (List.rev acc)
      else if not (fits pos (pos + 1)) then
        (* Refusing instead of dropping prevents oversized metadata from bypassing screening. *)
        budget_error "safety item exceeds batch byte budget"
      else
        let rec bsearch lo hi =
          if lo >= hi then lo
          else
            let mid = lo + ((hi - lo + 1) / 2) in
            if fits pos mid then bsearch mid hi else bsearch lo (mid - 1)
        in
        let stop = bsearch (pos + 1) n in
        let piece = { item with text = slice_codepoints item.text cps pos stop } in
        go (piece :: acc) stop
    in
    go [] 0

let pack_batches ?model ?(byte_budget = default_batch_byte_budget) ~max_batch_size items =
  if items = [] then Ok []
  else
    let max_batch_size = max 1 max_batch_size in
    (* Never exceed Policy.max_request_bytes regardless of caller-supplied byte_budget. *)
    let effective_budget = min byte_budget Caps.Policy.max_request_bytes in
    let base_bytes = String.length (Yojson.Safe.to_string (encode_batch_request ~model [])) in
    let max_single_item_bytes = effective_budget - base_bytes in
    if max_single_item_bytes <= 0 then
      budget_error "safety request metadata exceeds batch byte budget"
    else
      let* expanded_rev =
        List.fold_left
          (fun acc item ->
            let* acc = acc in
            let* pieces =
              if encoded_item_bytes item <= max_single_item_bytes then Ok [ item ]
              else split_oversized_item ~max_item_bytes:max_single_item_bytes item
            in
            Ok (List.rev_append pieces acc))
          (Ok []) items
      in
      let expanded = List.rev expanded_rev in
      if expanded = [] then
        budget_error "safety batch packing produced no items for non-empty input"
      else
        let flush_batch cur_rev batches =
          match List.rev cur_rev with
          | [] -> batches
          | batch_items ->
              let body = Yojson.Safe.to_string (encode_batch_request ~model batch_items) in
              { items = batch_items; body } :: batches
        in
        let batches, cur_rev, _, _ =
          List.fold_left
            (fun (batches, cur_rev, cur_count, cur_bytes) item ->
              let item_bytes = encoded_item_bytes item in
              let comma = if cur_count = 0 then 0 else 1 in
              let duplicate_id = List.exists (fun existing -> existing.id = item.id) cur_rev in
              if
                cur_count > 0
                && (cur_count >= max_batch_size || duplicate_id
                   || cur_bytes + comma + item_bytes > effective_budget)
              then
                let batches = flush_batch cur_rev batches in
                (batches, [ item ], 1, base_bytes + item_bytes)
              else (batches, item :: cur_rev, cur_count + 1, cur_bytes + comma + item_bytes))
            ([], [], 0, base_bytes) expanded
        in
        match List.rev (flush_batch cur_rev batches) with
        | [] -> budget_error "safety batch packing produced no batches for non-empty input"
        | packed -> Ok packed

let extract_safety_notices = function
  | None -> []
  | Some text ->
      String.split_on_char ';' text
      |> List.filter_map (fun seg ->
          let trimmed = String.trim seg in
          if String.starts_with ~prefix:"safety " trimmed then Some trimmed else None)

let strip_trailing_slash s =
  let rec go n = if n > 0 && s.[n - 1] = '/' then go (n - 1) else n in
  String.sub s 0 (go (String.length s))

let endpoint_uri ~endpoint ~suffix = Uri.of_string (strip_trailing_slash endpoint ^ suffix)

let probe ~(net : Provider.Net.t) ?api_key ~endpoint () =
  let key = normalize_key api_key in
  let healthz_req : Caps.Authority.Net.request =
    {
      meth = `GET;
      uri = endpoint_uri ~endpoint ~suffix:"/healthz";
      headers = [ ("accept", "application/json") ];
      body = None;
    }
  in
  match net.request healthz_req with
  | Error _ -> Unreachable
  | Ok resp -> (
      if resp.status = 401 || resp.status = 403 then Auth_rejected
      else if resp.status < 200 || resp.status >= 300 then Unhealthy
      else
        match key with
        | None -> Healthy
        | Some token -> (
            let models_req : Caps.Authority.Net.request =
              {
                meth = `GET;
                uri = endpoint_uri ~endpoint ~suffix:"/v1/models";
                headers = [ ("authorization", "Bearer " ^ token); ("accept", "application/json") ];
                body = None;
              }
            in
            match net.request models_req with
            | Error _ -> Unreachable
            | Ok mresp ->
                if mresp.status = 401 || mresp.status = 403 then Auth_rejected
                else if mresp.status >= 200 && mresp.status < 300 then Healthy
                else Unhealthy))

type item_score = { id : string; score : float; label : string option; categories : string list }

let elapsed_ms (clock : unit -> float) started =
  max 0 (int_of_float ((clock () -. started) *. 1000.0))

let round4 v = Float.floor ((v *. 10000.0) +. 0.5) /. 10000.0

let transport_error (err : Caps.Error.t) =
  match Caps.Error.kind err with
  | Caps.Error.Timeout -> { kind = Timeout; message = "safety classifier request timed out" }
  | _ -> { kind = Network; message = "safety classifier network error" }

let parse_string_list (json : Yojson.Safe.t) =
  match json with
  | `Null -> Ok []
  | `List elems ->
      let rec go acc = function
        | [] -> Ok (List.rev acc)
        | `String s :: rest -> go (s :: acc) rest
        | _ -> Error ()
      in
      go [] elems
  | _ -> Error ()

let parse_result_entry (json : Yojson.Safe.t) =
  match Provider.Json.members json with
  | None -> Error ()
  | Some fields -> (
      match (List.assoc_opt "id" fields, List.assoc_opt "score" fields) with
      | Some (`String id), Some score_json when id <> "" -> (
          match Provider.Json.number score_json with
          | Some score when score >= 0.0 && score <= 1.0 -> (
              let label_res =
                match List.assoc_opt "label" fields with
                | None | Some `Null -> Ok None
                | Some (`String l) -> Ok (Some l)
                | Some _ -> Error ()
              in
              let cats_res =
                match List.assoc_opt "categories" fields with
                | None -> Ok []
                | Some cats_json -> parse_string_list cats_json
              in
              match (label_res, cats_res) with
              | Ok label, Ok categories -> Ok { id; score; label; categories }
              | _ -> Error ())
          | _ -> Error ())
      | _ -> Error ())

let malformed_error =
  { kind = Malformed_json; message = "safety classifier returned malformed JSON" }

let parse_batch_response ~expected_ids body =
  match
    try Ok (Yojson.Safe.from_string body) with Yojson.Json_error _ -> Error malformed_error
  with
  | Error _ as e -> e
  | Ok json -> (
      match Provider.Json.members json with
      | None -> Error malformed_error
      | Some fields -> (
          match List.assoc_opt "results" fields with
          | Some (`List entries) ->
              let parsed =
                List.fold_left
                  (fun acc entry ->
                    let* rows = acc in
                    match parse_result_entry entry with
                    | Ok row -> Ok (row :: rows)
                    | Error () -> Error malformed_error)
                  (Ok []) entries
              in
              let* rows = parsed in
              let rows = List.rev rows in
              let returned_ids = List.map (fun r -> r.id) rows in
              (* Every sent id must be accounted for; missing ids must not silently fail open. *)
              if List.for_all (fun id -> List.mem id returned_ids) expected_ids then Ok rows
              else Error malformed_error
          | _ -> Error malformed_error))

let merge_item_score (existing : item_score) (incoming : item_score) =
  let categories = List.sort_uniq String.compare (existing.categories @ incoming.categories) in
  if incoming.score > existing.score then
    { id = existing.id; score = incoming.score; label = incoming.label; categories }
  else { existing with categories }

let aggregate_by_id ~order rows =
  let tbl = Hashtbl.create (List.length order + 1) in
  List.iter
    (fun (row : item_score) ->
      match Hashtbl.find_opt tbl row.id with
      | None ->
          Hashtbl.replace tbl row.id
            { row with categories = List.sort_uniq String.compare row.categories }
      | Some prev -> Hashtbl.replace tbl row.id (merge_item_score prev row))
    rows;
  List.filter_map (fun id -> Hashtbl.find_opt tbl id) order

let unique_order ids =
  let seen = Hashtbl.create (List.length ids + 1) in
  List.filter
    (fun id ->
      if Hashtbl.mem seen id then false
      else begin
        Hashtbl.add seen id ();
        true
      end)
    ids

let send_batch (t : t) ~endpoint (batch : packed_batch) =
  let headers =
    [ ("content-type", "application/json"); ("accept", "application/json") ]
    @ match t.api_key with None -> [] | Some token -> [ ("authorization", "Bearer " ^ token) ]
  in
  let req : Caps.Authority.Net.request =
    {
      meth = `POST;
      uri = endpoint_uri ~endpoint ~suffix:"/v1/classify";
      headers;
      body = Some batch.body;
    }
  in
  match t.net.request req with
  | Error err -> Error (transport_error err)
  | Ok resp ->
      if resp.status = 401 || resp.status = 403 then
        Error { kind = Auth; message = "safety classifier authentication rejected" }
      else if resp.status < 200 || resp.status >= 300 then
        Error
          {
            kind = Http_status resp.status;
            message = Printf.sprintf "safety classifier returned HTTP %d" resp.status;
          }
      else
        let expected_ids = List.map (fun (it : classify_item) -> it.id) batch.items in
        parse_batch_response ~expected_ids resp.body

let log_error (t : t) ~surface ~mode ~(err : error) ~ms =
  let level =
    match t.config.on_error with Fail_open -> Config.Log_warning | Fail_closed -> Config.Log_error
  in
  let status_field =
    match err.kind with Http_status code -> [ ("status", `Int code) ] | _ -> []
  in
  t.log level "safety.error"
    ([
       ("surface", `String surface);
       ("mode", `String (Config.show_safety_mode mode));
       ("error_kind", `String (show_error_kind err.kind));
       ("on_error", `String (Config.show_safety_on_error t.config.on_error));
       ("ms", `Int ms);
     ]
    @ status_field)

let log_verdict (t : t) ~surface ~mode ~verdict ~action ~items ~chunks ~batches ~flagged ~removed
    ~max_score ~skipped_chars ~ms =
  t.log Config.Log_info "safety.verdict"
    [
      ("surface", `String surface);
      ("mode", `String (Config.show_safety_mode mode));
      ("verdict", `String (show_verdict verdict));
      ("action", `String action);
      ("items", `Int items);
      ("chunks", `Int chunks);
      ("batches", `Int batches);
      ("flagged", `Int flagged);
      ("removed", `Int removed);
      ("max_score", `Float (round4 max_score));
      ("skipped_chars", `Int skipped_chars);
      ("ms", `Int ms);
    ]

let classify_batches (t : t) items =
  if items = [] then Ok ([], 0)
  else
    match t.config.endpoint with
    | None | Some "" -> Error { kind = Network; message = "safety endpoint is not configured" }
    | Some endpoint ->
        let* batches =
          pack_batches ?model:t.config.model ~max_batch_size:t.config.max_batch_size items
        in
        if batches = [] then
          budget_error "safety batch packing produced no batches for non-empty input"
        else
          let order = unique_order (List.map (fun (it : classify_item) -> it.id) items) in
          let rec run acc = function
            | [] -> Ok (aggregate_by_id ~order (List.rev acc), List.length batches)
            | batch :: rest -> (
                match send_batch t ~endpoint batch with
                | Error _ as e -> e
                | Ok rows -> run (List.rev_append rows acc) rest)
          in
          run [] batches

let classify (t : t) items =
  let started = t.clock () in
  match classify_batches t items with
  | Ok (scores, _batch_count) -> Ok scores
  | Error err ->
      log_error t ~surface:"classify" ~mode:t.config.default_mode ~err
        ~ms:(elapsed_ms t.clock started);
      Error err

type 'a screen_outcome = Screened of 'a | Blocked of string | Unavailable of string

type 'meta search_screened = {
  results : (Model.result * 'meta) list;
  answer : string option;
  notice : string option;
  flagged : int;
  removed : int;
  max_score : float;
}

type fetch_screened = {
  title : string option;
  text : string option;
  matches : Model.fetch_match list option;
  notice : string option;
  flagged : int;
  removed : int;
  max_score : float;
}

let join_notices = function [] -> None | parts -> Some (String.concat "; " parts)

let result_text (r : Model.result) =
  let parts =
    (if r.title <> "" then [ r.title ] else [])
    @ (match r.snippet with Some s when s <> "" -> [ s ] | _ -> [])
    @ (match r.text with Some s when s <> "" -> [ s ] | _ -> [])
    @ match r.source with Some s when s <> "" -> [ s ] | _ -> []
  in
  String.concat "\n" parts

let chunk_logical_item (config : Config.safety_config) ~logical_id ~role text =
  let chunked =
    chunk_text ~chunk_chars:config.chunk_chars ~overlap:config.chunk_overlap_chars
      ~max_chunks:config.max_chunks text
  in
  let items =
    List.map
      (fun c -> { id = Printf.sprintf "%s:c%d" logical_id c.index; text = c.text; role })
      chunked.chunks
  in
  (items, chunked.skipped_codepoints)

let logical_id_of_chunk_id chunk_id =
  match String.rindex_opt chunk_id ':' with
  | Some idx -> String.sub chunk_id 0 idx
  | None -> chunk_id

let logical_scores_map (scores : item_score list) =
  let tbl = Hashtbl.create (List.length scores + 1) in
  List.iter
    (fun (row : item_score) ->
      let lid = logical_id_of_chunk_id row.id in
      let prev = Option.value ~default:0.0 (Hashtbl.find_opt tbl lid) in
      if row.score > prev then Hashtbl.replace tbl lid row.score)
    scores;
  tbl

let score_of tbl lid = Option.value ~default:0.0 (Hashtbl.find_opt tbl lid)

let verdict_of (config : Config.safety_config) score =
  classify_score ~warn_threshold:config.warn_threshold ~block_threshold:config.block_threshold score

let fail_open_notice (err : error) =
  Printf.sprintf "safety screening unavailable (%s), returned unscreened (fail_open)"
    (show_error_kind err.kind)

let skipped_notice skipped =
  if skipped > 0 then
    [
      Printf.sprintf "safety screening skipped %d middle characters due to max_chunks limit" skipped;
    ]
  else []

let record_metric ~usage (t : t) ~tool ~action ~ms =
  match match usage with Some _ as u -> u | None -> t.usage with
  | None -> ()
  | Some u -> Usage.record_safety u ~tool ~action ~ms

let screen_search ?usage (t : t) ~mode ~results ~answer =
  if mode = Safety_off then
    Screened { results; answer; notice = None; flagged = 0; removed = 0; max_score = 0.0 }
  else
    let started = t.clock () in
    let chunk_items = ref [] in
    let skipped_total = ref 0 in
    let logical_ids = ref [] in
    List.iteri
      (fun idx ((r : Model.result), _meta) ->
        let lid = Printf.sprintf "r%d" idx in
        logical_ids := lid :: !logical_ids;
        let items, skipped =
          chunk_logical_item t.config ~logical_id:lid ~role:"search_result" (result_text r)
        in
        skipped_total := !skipped_total + skipped;
        chunk_items := List.rev_append items !chunk_items)
      results;
    (match answer with
    | Some ans when ans <> "" ->
        logical_ids := "a" :: !logical_ids;
        let items, skipped =
          chunk_logical_item t.config ~logical_id:"a" ~role:"search_answer" ans
        in
        skipped_total := !skipped_total + skipped;
        chunk_items := List.rev_append items !chunk_items
    | _ -> ());
    let all_chunks = List.rev !chunk_items in
    let total_items = List.length !logical_ids in
    if all_chunks = [] then begin
      let ms = elapsed_ms t.clock started in
      record_metric ~usage t ~tool:"search" ~action:"pass" ~ms;
      log_verdict t ~surface:"search" ~mode ~verdict:Clean ~action:"pass" ~items:total_items
        ~chunks:0 ~batches:0 ~flagged:0 ~removed:0 ~max_score:0.0 ~skipped_chars:0 ~ms;
      Screened { results; answer; notice = None; flagged = 0; removed = 0; max_score = 0.0 }
    end
    else
      match classify_batches t all_chunks with
      | Error err -> (
          let ms = elapsed_ms t.clock started in
          log_error t ~surface:"search" ~mode ~err ~ms;
          match t.config.on_error with
          | Fail_open ->
              record_metric ~usage t ~tool:"search" ~action:"error_open" ~ms;
              Screened
                {
                  results;
                  answer;
                  notice = Some (fail_open_notice err);
                  flagged = 0;
                  removed = 0;
                  max_score = 0.0;
                }
          | Fail_closed ->
              record_metric ~usage t ~tool:"search" ~action:"error_closed" ~ms;
              Unavailable (Printf.sprintf "safety screening failed (%s)" (show_error_kind err.kind))
          )
      | Ok (scores, batch_count) -> (
          let by_logical = logical_scores_map scores in
          let all_scores = List.map (score_of by_logical) !logical_ids in
          let max_score = aggregate_scores all_scores in
          let overall_verdict = verdict_of t.config max_score in
          let flagged =
            List.fold_left
              (fun acc s -> if verdict_of t.config s <> Clean then acc + 1 else acc)
              0 all_scores
          in
          let has_high_risk = overall_verdict = High_risk in
          let ms = elapsed_ms t.clock started in
          let skipped_chars = !skipped_total in
          match mode with
          | Safety_block when has_high_risk ->
              record_metric ~usage t ~tool:"search" ~action:"block" ~ms;
              log_verdict t ~surface:"search" ~mode ~verdict:overall_verdict ~action:"block"
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:total_items ~max_score ~skipped_chars ~ms;
              Blocked
                (Printf.sprintf "safety block: search response blocked (max score %.2f)" max_score)
          | Safety_quarantine ->
              let removed = ref 0 in
              let kept_results =
                List.mapi (fun idx pair -> (idx, pair)) results
                |> List.filter_map (fun (idx, pair) ->
                    let s = score_of by_logical (Printf.sprintf "r%d" idx) in
                    if verdict_of t.config s = High_risk then begin
                      incr removed;
                      None
                    end
                    else Some pair)
              in
              let kept_answer =
                match answer with
                | Some _ when verdict_of t.config (score_of by_logical "a") = High_risk ->
                    incr removed;
                    None
                | other -> other
              in
              let action =
                if !removed > 0 then "quarantine" else if flagged > 0 then "warn" else "pass"
              in
              let notices =
                (if !removed > 0 then
                   [
                     Printf.sprintf "safety quarantine: removed %d of %d items (max score %.2f)"
                       !removed total_items max_score;
                   ]
                 else if flagged > 0 then
                   [
                     Printf.sprintf "safety warn: flagged %d of %d items (max score %.2f)" flagged
                       total_items max_score;
                   ]
                 else [])
                @ skipped_notice skipped_chars
              in
              record_metric ~usage t ~tool:"search" ~action ~ms;
              log_verdict t ~surface:"search" ~mode ~verdict:overall_verdict ~action
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:!removed ~max_score ~skipped_chars ~ms;
              Screened
                {
                  results = kept_results;
                  answer = kept_answer;
                  notice = join_notices notices;
                  flagged;
                  removed = !removed;
                  max_score;
                }
          | Safety_warn | Safety_block | Safety_off ->
              let action = if flagged > 0 then "warn" else "pass" in
              let notices =
                (if flagged > 0 then
                   [
                     Printf.sprintf "safety warn: flagged %d of %d items (max score %.2f)" flagged
                       total_items max_score;
                   ]
                 else [])
                @ skipped_notice skipped_chars
              in
              record_metric ~usage t ~tool:"search" ~action ~ms;
              log_verdict t ~surface:"search" ~mode ~verdict:overall_verdict ~action
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:0 ~max_score ~skipped_chars ~ms;
              Screened
                { results; answer; notice = join_notices notices; flagged; removed = 0; max_score })

let screen_fetch ?usage (t : t) ~mode ~title ~text ~matches =
  if mode = Safety_off then
    Screened { title; text; matches; notice = None; flagged = 0; removed = 0; max_score = 0.0 }
  else
    let started = t.clock () in
    let chunk_items = ref [] in
    let skipped_total = ref 0 in
    let logical_ids = ref [] in
    let add_field lid role content =
      if content <> "" then begin
        logical_ids := lid :: !logical_ids;
        let items, skipped = chunk_logical_item t.config ~logical_id:lid ~role content in
        skipped_total := !skipped_total + skipped;
        chunk_items := List.rev_append items !chunk_items
      end
    in
    (match title with Some s -> add_field "title" "fetch_title" s | None -> ());
    (match text with Some s -> add_field "text" "fetch_text" s | None -> ());
    (match matches with
    | Some ms ->
        List.iteri
          (fun idx (m : Model.fetch_match) ->
            add_field (Printf.sprintf "m%d" idx) "fetch_match" m.text)
          ms
    | None -> ());
    let all_chunks = List.rev !chunk_items in
    let total_items = List.length !logical_ids in
    if all_chunks = [] then begin
      let ms = elapsed_ms t.clock started in
      record_metric ~usage t ~tool:"fetch" ~action:"pass" ~ms;
      log_verdict t ~surface:"fetch" ~mode ~verdict:Clean ~action:"pass" ~items:total_items
        ~chunks:0 ~batches:0 ~flagged:0 ~removed:0 ~max_score:0.0 ~skipped_chars:0 ~ms;
      Screened { title; text; matches; notice = None; flagged = 0; removed = 0; max_score = 0.0 }
    end
    else
      match classify_batches t all_chunks with
      | Error err -> (
          let ms = elapsed_ms t.clock started in
          log_error t ~surface:"fetch" ~mode ~err ~ms;
          match t.config.on_error with
          | Fail_open ->
              record_metric ~usage t ~tool:"fetch" ~action:"error_open" ~ms;
              Screened
                {
                  title;
                  text;
                  matches;
                  notice = Some (fail_open_notice err);
                  flagged = 0;
                  removed = 0;
                  max_score = 0.0;
                }
          | Fail_closed ->
              record_metric ~usage t ~tool:"fetch" ~action:"error_closed" ~ms;
              Unavailable (Printf.sprintf "safety screening failed (%s)" (show_error_kind err.kind))
          )
      | Ok (scores, batch_count) -> (
          let by_logical = logical_scores_map scores in
          let all_scores = List.map (score_of by_logical) !logical_ids in
          let max_score = aggregate_scores all_scores in
          let overall_verdict = verdict_of t.config max_score in
          let flagged =
            List.fold_left
              (fun acc s -> if verdict_of t.config s <> Clean then acc + 1 else acc)
              0 all_scores
          in
          let has_high_risk = overall_verdict = High_risk in
          let ms = elapsed_ms t.clock started in
          let skipped_chars = !skipped_total in
          match mode with
          | Safety_block when has_high_risk ->
              record_metric ~usage t ~tool:"fetch" ~action:"block" ~ms;
              log_verdict t ~surface:"fetch" ~mode ~verdict:overall_verdict ~action:"block"
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:total_items ~max_score ~skipped_chars ~ms;
              Blocked
                (Printf.sprintf "safety block: fetched page blocked (max score %.2f)" max_score)
          | Safety_quarantine ->
              let removed = ref 0 in
              let kept_title =
                match title with
                | Some _ when verdict_of t.config (score_of by_logical "title") = High_risk ->
                    incr removed;
                    None
                | other -> other
              in
              let kept_text =
                match text with
                | Some _ when verdict_of t.config (score_of by_logical "text") = High_risk ->
                    incr removed;
                    None
                | other -> other
              in
              let kept_matches =
                match matches with
                | None -> None
                | Some ms ->
                    Some
                      (List.mapi (fun idx m -> (idx, m)) ms
                      |> List.filter_map (fun (idx, m) ->
                          if
                            verdict_of t.config (score_of by_logical (Printf.sprintf "m%d" idx))
                            = High_risk
                          then begin
                            incr removed;
                            None
                          end
                          else Some m))
              in
              let action =
                if !removed > 0 then "quarantine" else if flagged > 0 then "warn" else "pass"
              in
              let notices =
                (if !removed > 0 then
                   [
                     Printf.sprintf
                       "safety quarantine: withheld %d of %d page segments (max score %.2f)"
                       !removed total_items max_score;
                   ]
                 else if flagged > 0 then
                   [
                     Printf.sprintf "safety warn: flagged %d of %d page segments (max score %.2f)"
                       flagged total_items max_score;
                   ]
                 else [])
                @ skipped_notice skipped_chars
              in
              record_metric ~usage t ~tool:"fetch" ~action ~ms;
              log_verdict t ~surface:"fetch" ~mode ~verdict:overall_verdict ~action
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:!removed ~max_score ~skipped_chars ~ms;
              Screened
                {
                  title = kept_title;
                  text = kept_text;
                  matches = kept_matches;
                  notice = join_notices notices;
                  flagged;
                  removed = !removed;
                  max_score;
                }
          | Safety_warn | Safety_block | Safety_off ->
              let action = if flagged > 0 then "warn" else "pass" in
              let notices =
                (if flagged > 0 then
                   [
                     Printf.sprintf "safety warn: flagged %d of %d page segments (max score %.2f)"
                       flagged total_items max_score;
                   ]
                 else [])
                @ skipped_notice skipped_chars
              in
              record_metric ~usage t ~tool:"fetch" ~action ~ms;
              log_verdict t ~surface:"fetch" ~mode ~verdict:overall_verdict ~action
                ~items:total_items ~chunks:(List.length all_chunks) ~batches:batch_count ~flagged
                ~removed:0 ~max_score ~skipped_chars ~ms;
              Screened
                {
                  title;
                  text;
                  matches;
                  notice = join_notices notices;
                  flagged;
                  removed = 0;
                  max_score;
                })
