(** Content safety screening: policy resolution, UTF-8 chunking, request batch packing, health
    probes, classifier HTTP client, and search/fetch screening helpers.

    All length and overlap limits count Unicode codepoints via {!Seekwright_text.Utf8}, while batch
    packing measures serialized UTF-8 JSON bytes against {!Mcp_caps.Policy.max_request_bytes}. Log
    events ([safety.verdict], [safety.error]) carry only counts, scores, timings, and constant error
    kinds, never payload text, tokens, or credentials. *)

type log = Log.log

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
(** Bounded classifier failure; [message] never carries response bodies, URLs, or credentials. *)

val show_error_kind : error_kind -> string
(** Constant low-cardinality label for structured logs ([timeout], [network], [auth], [http_status],
    [malformed_json], [request_too_large]). *)

type probe_outcome = Healthy | Auth_rejected | Unhealthy | Unreachable

val show_probe_outcome : probe_outcome -> string

type verdict =
  | Clean  (** score < [warn_threshold] *)
  | Warn  (** [warn_threshold] <= score < [block_threshold] *)
  | High_risk  (** score >= [block_threshold] *)

val show_verdict : verdict -> string
val verdict_rank : verdict -> int

val classify_score : warn_threshold:float -> block_threshold:float -> float -> verdict
(** Maps a normalized score in [[0.0, 1.0]] to its threshold band. [block_threshold] is checked
    first so equal thresholds map scores at the boundary to {!High_risk}. *)

val aggregate_scores : float list -> float
(** Conservative OR aggregation: maximum score across chunks, or [0.0] for an empty list. *)

(** {1 Mode resolution} *)

val mode_rank : mode -> int
(** Severity order: [off < warn < quarantine < block]. *)

val resolve_mode : Config.safety_config -> mode option -> (mode, string) result
(** Resolve the effective mode from server config and an optional per-call override. When
    [config.enabled] is [false], any non-[Safety_off] request is refused. When enabled, upgrades are
    always allowed and downgrades below [config.default_mode] are allowed only while
    [config.allow_caller_downgrade] is [true]. *)

type t

val create :
  Config.safety_config ->
  net:Provider.Net.t ->
  ?api_key:string ->
  ?usage:Usage.t ->
  ?log:log ->
  clock:(unit -> float) ->
  unit ->
  t
(** [create config ~net ?api_key ?usage ?log ~clock ()]. [~clock] returns monotonic seconds for [ms]
    log fields and Prometheus duration metrics. An empty [api_key] is treated as absent. *)

val resolve_for_call :
  safety:t option -> Config.safety_config -> mode option -> (mode, string) result
(** Pre-dispatch resolution: runs {!resolve_mode} and refuses any non-[Safety_off] mode when no
    screener instance is available. *)

(** {1 Chunking and batch packing} *)

type chunk = {
  index : int;  (** 0-based index in the selected chunk list *)
  start_cp : int;  (** 0-based inclusive start offset in Unicode codepoints *)
  end_cp : int;  (** exclusive end offset in Unicode codepoints *)
  text : string;
}

type chunked = {
  chunks : chunk list;
  total_codepoints : int;
  skipped_codepoints : int;
      (** exact count of codepoints in the original text not covered by any selected chunk *)
}

val chunk_text : chunk_chars:int -> overlap:int -> max_chunks:int -> string -> chunked
(** Split text on UTF-8 codepoint boundaries with [overlap] codepoints between consecutive windows.
    When candidate windows exceed [max_chunks], keeps the head and tail windows (first
    [max_chunks - 2] and last 2 for [max_chunks >= 3]; first 1 and last 1 for [max_chunks = 2];
    first 1 for [max_chunks = 1]) and reports the exact uncovered middle codepoint count. *)

type classify_item = { id : string; text : string; role : string }

type packed_batch = { items : classify_item list; body : string }
(** One serialized [POST /v1/classify] request body, guaranteed
    [<= Mcp_caps.Policy.max_request_bytes]. *)

val default_batch_byte_budget : int
(** [Mcp_caps.Policy.max_request_bytes - 1024]. *)

val pack_batches :
  ?model:string ->
  ?byte_budget:int ->
  max_batch_size:int ->
  classify_item list ->
  (packed_batch list, error) result
(** Byte-aware greedy packing of items into serialized JSON request bodies. Each batch holds at most
    [max_batch_size] items with distinct [id]s and a serialized byte length at most
    [min byte_budget Mcp_caps.Policy.max_request_bytes]. Single items whose JSON encoding exceeds
    the budget are split on UTF-8 codepoint boundaries so the byte ceiling holds for arbitrary text.
    Returns [Error { kind = Request_too_large; _ }] if request or item metadata leaves insufficient
    byte budget to encode a non-empty input, rather than dropping items. *)

(** {1 Notices} *)

val extract_safety_notices : string option -> string list
(** Split a semicolon-joined [notice] string and return trimmed segments starting with ["safety "].
*)

(** {1 Health probe and classifier client} *)

val probe : net:Provider.Net.t -> ?api_key:string -> endpoint:string -> unit -> probe_outcome
(** Run [GET <endpoint>/healthz], and when [api_key] is non-empty also [GET <endpoint>/v1/models]
    with [Authorization: Bearer <api_key>]. Never invokes [/v1/classify]. *)

type item_score = { id : string; score : float; label : string option; categories : string list }

val classify : t -> classify_item list -> (item_score list, error) result
(** Classify items via [POST <endpoint>/v1/classify] using {!pack_batches}. Merges scores across
    split chunks sharing an [id] via conservative OR (maximum score) and preserves first-seen [id]
    order. *)

(** {1 Screening helpers} *)

type 'a screen_outcome =
  | Screened of 'a
  | Blocked of string  (** [Safety_block] rejected high-risk content *)
  | Unavailable of string  (** classifier failed under {!Fail_closed} *)

type 'meta search_screened = {
  results : (Model.result * 'meta) list;
  answer : string option;
  notice : string option;
  flagged : int;
  removed : int;
  max_score : float;
}

val screen_search :
  ?usage:Usage.t ->
  t ->
  mode:mode ->
  results:(Model.result * 'meta) list ->
  answer:string option ->
  'meta search_screened screen_outcome
(** Screen lockstep search results and optional answer using text metadata only ([title], [snippet],
    [text], [source], and [answer]). Never downloads or classifies image pixels; callers needing
    adult-content image filtering must pass [safe_search = Some true] and check [notice].
    [Safety_off] performs no network I/O and returns inputs unchanged. Under {!Fail_open},
    classifier failures return inputs unscreened with a ["safety "] notice. [?usage] overrides any
    recorder passed to {!create}. *)

type fetch_screened = {
  title : string option;
  text : string option;
  matches : Model.fetch_match list option;
  notice : string option;
  flagged : int;
  removed : int;
  max_score : float;
}

val screen_fetch :
  ?usage:Usage.t ->
  t ->
  mode:mode ->
  title:string option ->
  text:string option ->
  matches:Model.fetch_match list option ->
  fetch_screened screen_outcome
(** Screen fetched page [title], [text], and [matches]. [Safety_off] performs no network I/O and
    returns inputs unchanged. Under {!Fail_open}, classifier failures return inputs unscreened with
    a ["safety "] notice. [?usage] overrides any recorder passed to {!create}. *)
