(** FreeSerp — keyless, whole-web SERP index.

    FreeSerp requires no API key and cannot bill. Part of the default free provider set.

    Endpoint: [GET https://freeserp.ai/api.php?index=web].

    [engine_fallback: true] indicates upstream web engine unavailability, treated as a transient
    refusal. Supports [language] and [recency]; domain and safe-search constraints are dropped. *)

val name : string
(** ["freeserp"], the config key and the [provider] every response names. *)

val endpoint : Uri.t
(** [https://freeserp.ai/api.php]. *)

val agent : string
(** Attributable client identifier sent upstream. *)

val max_size : int
(** Documented maximum result count (100). *)

val make :
  cost_for:(int -> float) ->
  ?snippet_chars:int ->
  now:(unit -> float) ->
  net:Seekwright.Provider.Net.t ->
  unit ->
  Seekwright.Provider.t
(** Constructs the FreeSerp provider. [now] must return the current timestamp in seconds since Unix
    epoch. *)

val parse : snippet_chars:int -> Yojson.Safe.t -> limit:int -> Seekwright.Provider.hit list
(** Parses hits from [results[]]. *)

val probe_query : (string * string list) list
(** Query parameters for the connectivity probe: [index=web], [q=probe], [size=1], plus the
    self-identifying [agent] and [website] parameters sent on live searches. *)

val probe_ok : Mcp_caps.Authority.Net.response -> bool
(** Whether a [--check] or health-monitor response indicates a live web index. Returns [false] on
    non-2xx responses, non-JSON 2xx bodies, or a 2xx JSON object carrying ["engine_fallback": true].
*)
