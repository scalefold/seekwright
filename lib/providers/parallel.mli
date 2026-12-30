(** Parallel — web and image search backend with REST (billed) and MCP (anonymous free) halves.

    [parallel] uses the REST API with structured filter parameters (domains, recency, location,
    mode). [parallel:free] uses the hosted MCP endpoint anonymously. Both halves share web and image
    [results[]] parsing logic. *)

val endpoint : Uri.t
(** [https://api.parallel.ai/v1/search], the REST web search endpoint. *)

val images_endpoint : Uri.t
(** [https://api.parallel.ai/v1/images/search], the REST image search endpoint. *)

val mcp_uri : Uri.t
(** [https://mcp.parallel.ai/mcp], the hosted MCP endpoint. *)

val mcp_tool : string
(** [web_search] tool name on the MCP endpoint. *)

val mcp_image_tool : string
(** [image_search] tool name on the MCP endpoint. *)

val recency_days : Seekwright.Model.recency -> int
(** Window length in days: Day (1), Week (7), Month (30), Year (365). *)

val after_date : now:(unit -> float) -> Seekwright.Model.recency -> string
(** Formats [YYYY-MM-DD] for the recency window boundary relative to [now]. *)

val parse_results : Yojson.Safe.t -> limit:int -> text_chars:int -> Seekwright.Provider.hit list
(** Parses web hits from [results[]], mapping excerpts to text. *)

val parse_image_results : Yojson.Safe.t -> limit:int -> Seekwright.Provider.hit list
(** Parses image hits from [results[]], validating image/thumbnail URLs and preserving complete
    dimension pairs without cross-source mixing. *)

val make :
  cost_for:(int -> float) ->
  ?image_cost_for:(int -> float) ->
  ?text_chars:int ->
  ?mode:string ->
  key:string ->
  now:(unit -> float) ->
  net:Seekwright.Provider.Net.t ->
  unit ->
  Seekwright.Provider.t
(** Constructs the billed REST provider. [cost_for], [key], [now], and [net] are mandatory;
    [image_cost_for] defaults to [cost_for]. *)

val make_mcp :
  cost_for:(int -> float) ->
  ?text_chars:int ->
  name:string ->
  uri:Uri.t ->
  net:Seekwright.Provider.Net.t ->
  unit ->
  Seekwright.Provider.session
(** Constructs the anonymous hosted-MCP provider for [parallel:free]. *)
