(** Scrappa — search-light and image Google SERP backend.

    Endpoints: [GET https://scrappa.co/api/search-light] for web search and
    [GET https://scrappa.co/api/images] for image search, with API key header.

    Billed flat per request. Result count is capped at 20. Web search supports domains via site
    operators, country ([gl]), language ([hl]), recency ([dateRestrict]), and safe search ([safe]).
    Image search supports domains via site operators and reports unverified filters as ignored.

    402 or 429 indicates credit exhaustion or rate limiting. *)

val name : string
(** ["scrappa"], the config key and the [provider] every response names. *)

val endpoint : Uri.t
(** [https://scrappa.co/api/search-light]. *)

val images_endpoint : Uri.t
(** [https://scrappa.co/api/images]. *)

val max_num : int
(** Documented maximum result count (20). *)

val make :
  cost_for:(int -> float) ->
  ?snippet_chars:int ->
  key:string ->
  net:Seekwright.Provider.Net.t ->
  unit ->
  Seekwright.Provider.t
(** Constructs the Scrappa provider. [cost_for], [key], and [net] are mandatory. *)

val parse : snippet_chars:int -> Yojson.Safe.t -> limit:int -> Seekwright.Provider.hit list
(** Parses hits from [organic_results[]]. *)

val parse_images : Yojson.Safe.t -> limit:int -> Seekwright.Provider.hit list
(** Parses image hits from [data.results[]]. *)
