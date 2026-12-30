exception Route_refused of string

type name = string

type rung_status = Skip | Incapable | Unpermitted | Open | Candidate

type rung = { name : name; status : rung_status }

let show_rung_status = function
  | Skip -> "skip"
  | Incapable -> "incapable"
  | Unpermitted -> "unpermitted"
  | Open -> "open"
  | Candidate -> "candidate"

type search_table = {
  providers : name list;
  default : name option;
  permitted : name list option;
  fallback : name list;
  free_fallback : name list;
  free : name list;
  free_order : name list;
  effective : name list;
  image_default : name option;
  image_fallback : name list;
  image_capable : name list;
  known_image_capable : name list;
}

type fetch_table = { built : name list; primary : name option }

type search_mode = Free

type search_type = Web | Image

let quoted name = "'" ^ name ^ "'"

let sorted_names names =
  let rec step acc = function
    | [] -> List.rev acc
    | head :: rest -> step (if List.mem head acc then acc else head :: acc) rest
  in
  List.sort String.compare (step [] names)

let permitted_names table = match table.permitted with None -> [] | Some names -> names

let is_permitted table name =
  match table.permitted with None -> true | Some names -> List.mem name names

let unnamed_walks_free table =
  table.default = None && table.effective <> []
  && List.for_all (fun name -> List.mem name table.free) table.effective

let free_candidates table =
  if table.free_fallback = [] then table.free_order else table.free_fallback

let is_capable table search_type name =
  match search_type with Web -> true | Image -> List.mem name table.image_capable

let free_walk ?(search_type = Web) table =
  List.filter
    (fun fallback ->
      List.mem fallback table.providers && List.mem fallback table.free
      && is_permitted table fallback
      && is_capable table search_type fallback)
    (free_candidates table)

let available_providers table = List.filter (is_permitted table) table.providers

let available_image_providers table =
  List.filter
    (fun name -> is_permitted table name && List.mem name table.image_capable)
    table.providers

let format_available = function [] -> "none" | names -> String.concat ", " names

let known_free_image_providers table =
  sorted_names (List.filter (fun name -> List.mem name table.known_image_capable) table.free)

let has_permitted_image_default table =
  match table.image_default with
  | Some d -> List.mem d table.providers && is_permitted table d && List.mem d table.image_capable
  | None -> (
      match table.default with
      | Some d ->
          List.mem d table.providers && is_permitted table d && List.mem d table.image_capable
      | None -> false)

let no_permitted_message = "No search providers are permitted on this server."

let not_permitted ?(search_type = Web) table requested =
  match permitted_names table with
  | [] ->
      Printf.sprintf "Provider %s is not permitted on this server. %s" (quoted requested)
        no_permitted_message
  | permitted -> (
      let avail =
        match search_type with
        | Web -> available_providers table
        | Image -> available_image_providers table
      in
      if avail = [] then
        match search_type with
        | Web ->
            Printf.sprintf
              "Provider %s is not permitted on this server. Permitted: %s (none enabled)."
              (quoted requested) (String.concat ", " permitted)
        | Image ->
            Printf.sprintf
              "Provider %s is not permitted on this server. Permitted: %s. Available image \
               providers: none."
              (quoted requested) (String.concat ", " permitted)
      else
        let recovery =
          match search_type with
          | Web -> (
              match table.default with
              | Some default when is_permitted table default ->
                  "Retry with one of those, or omit `provider` to use the default."
              | Some _ | None -> "Retry with one of those.")
          | Image ->
              if has_permitted_image_default table then
                "Retry with one of those, or omit `provider` to use the default."
              else "Retry with one of those."
        in
        match search_type with
        | Web ->
            Printf.sprintf "Provider %s is not permitted on this server. Permitted: %s. %s"
              (quoted requested) (String.concat ", " permitted) recovery
        | Image ->
            Printf.sprintf
              "Provider %s is not permitted on this server. Permitted: %s. Available image \
               providers: %s. %s"
              (quoted requested) (String.concat ", " permitted) (format_available avail) recovery)

let default_not_permitted table default =
  match permitted_names table with
  | [] ->
      Printf.sprintf "The default provider %s is not permitted on this server. %s" (quoted default)
        no_permitted_message
  | permitted ->
      Printf.sprintf
        "The default provider %s is not permitted on this server. Permitted: %s. Pass `provider` \
         with one of those."
        (quoted default) (String.concat ", " permitted)

let image_default_not_permitted table default =
  match permitted_names table with
  | [] ->
      Printf.sprintf "The default image provider %s is not permitted on this server. %s"
        (quoted default) no_permitted_message
  | permitted ->
      Printf.sprintf
        "The default image provider %s is not permitted on this server. Permitted: %s. Pass \
         `provider` with one of those."
        (quoted default) (String.concat ", " permitted)

let resolve_free_web table =
  match free_walk ~search_type:Web table with
  | first :: _ -> first
  | [] ->
      let enabled_free =
        List.filter
          (fun fallback -> List.mem fallback table.providers && List.mem fallback table.free)
          (free_candidates table)
      in
      if enabled_free <> [] then
        let permitted_note =
          match permitted_names table with
          | [] -> no_permitted_message
          | names -> "Permitted: " ^ String.concat ", " names ^ "."
        in
        raise
          (Route_refused
             (Printf.sprintf
                "No permitted free provider is enabled on this server, so a mode=\"free\" search \
                 has nothing to try. %s The free providers are: %s."
                permitted_note
                (String.concat ", " (sorted_names table.free))))
      else
        raise
          (Route_refused
             (Printf.sprintf
                "No free provider is enabled on this server, so a mode=\"free\" search has nothing \
                 to try. The free providers are: %s."
                (String.concat ", " (sorted_names table.free))))

let resolve_free_mode table ~search_type =
  match search_type with
  | Web -> resolve_free_web table
  | Image -> (
      match free_walk ~search_type:Image table with
      | first :: _ -> first
      | [] ->
          let known_free_image = known_free_image_providers table in
          if known_free_image = [] then
            raise (Route_refused "No free image-capable providers are supported by this build.")
          else
            let enabled_free_image =
              List.filter
                (fun fallback ->
                  List.mem fallback table.providers && List.mem fallback table.free
                  && is_capable table Image fallback)
                (free_candidates table)
            in
            if enabled_free_image <> [] then
              let permitted_note =
                match permitted_names table with
                | [] -> no_permitted_message
                | names -> "Permitted: " ^ String.concat ", " names ^ "."
              in
              raise
                (Route_refused
                   (Printf.sprintf
                      "No permitted free image provider is enabled on this server, so a \
                       mode=\"free\" image search has nothing to try. %s The free image providers \
                       are: %s."
                      permitted_note
                      (String.concat ", " known_free_image)))
            else
              raise
                (Route_refused
                   (Printf.sprintf
                      "No free image provider is enabled on this server, so a mode=\"free\" image \
                       search has nothing to try. The free image providers are: %s."
                      (String.concat ", " known_free_image))))

(* Unnamed all-free image walk: never mentions mode="free" on refusal because
   the caller did not request mode="free". *)
let resolve_unnamed_free table ~search_type =
  match search_type with
  | Web -> resolve_free_web table
  | Image -> (
      match free_walk ~search_type:Image table with
      | first :: _ -> first
      | [] ->
          let known_free_image = known_free_image_providers table in
          if known_free_image = [] then
            raise (Route_refused "No free image-capable providers are supported by this build.")
          else
            raise
              (Route_refused
                 (Printf.sprintf
                    "No enabled free provider on this server supports image search. Enable a free \
                     image provider (%s) or configure `[search] image_default`."
                    (String.concat ", " known_free_image))))

let resolve_image_search table requested =
  let available_image = available_image_providers table in
  let avail_text = format_available available_image in
  let empty_permitted = table.permitted = Some [] in
  match requested with
  | Some requested ->
      if not (List.mem requested table.providers) then
        begin if
          empty_permitted || (available_providers table = [] && not (is_permitted table requested))
        then raise (Route_refused (not_permitted ~search_type:Image table requested))
        else if available_image = [] then
          raise
            (Route_refused
               (Printf.sprintf
                  "Provider %s is not enabled on this server. Available image providers: none."
                  (quoted requested)))
        else
          let recovery =
            if has_permitted_image_default table then
              "Retry with one of those, or omit `provider` to use the default."
            else "Retry with one of those."
          in
          raise
            (Route_refused
               (Printf.sprintf
                  "Provider %s is not enabled on this server. Available image providers: %s. %s"
                  (quoted requested) avail_text recovery))
        end
      else if not (is_permitted table requested) then
        raise (Route_refused (not_permitted ~search_type:Image table requested))
      else if not (is_capable table Image requested) then
        if available_image = [] then
          raise
            (Route_refused
               (Printf.sprintf
                  "Provider %s does not support image search. Available image providers: none."
                  (quoted requested)))
        else
          let recovery =
            if has_permitted_image_default table then
              "Retry with one of those, or omit `provider` to use the default."
            else "Retry with one of those."
          in
          raise
            (Route_refused
               (Printf.sprintf
                  "Provider %s does not support image search. Available image providers: %s. %s"
                  (quoted requested) avail_text recovery))
      else requested
  | None -> (
      match table.image_default with
      | Some d ->
          if not (is_permitted table d) then
            raise (Route_refused (image_default_not_permitted table d))
          else if not (List.mem d table.providers) then
            raise
              (Route_refused
                 (Printf.sprintf
                    "The default image provider %s is not enabled on this server. Available image \
                     providers: %s."
                    (quoted d) avail_text))
          else if not (is_capable table Image d) then
            raise
              (Route_refused
                 (Printf.sprintf
                    "The default image provider %s does not support image search. Available image \
                     providers: %s."
                    (quoted d) avail_text))
          else d
      | None -> (
          match table.default with
          | Some d when is_capable table Image d ->
              if not (is_permitted table d) then
                raise (Route_refused (default_not_permitted table d))
              else d
          | Some d ->
              let free_hint =
                if free_walk ~search_type:Image table <> [] then
                  " Or pass mode=\"free\" to use a free image provider."
                else ""
              in
              let msg =
                if available_image = [] then
                  Printf.sprintf
                    "The default provider %s does not support image search. Configure `[search] \
                     image_default` with an image-capable provider. Available image providers: \
                     none.%s"
                    (quoted d) free_hint
                else
                  Printf.sprintf
                    "The default provider %s does not support image search. Available image \
                     providers: %s. Pass `provider` with one of those, or set `[search] \
                     image_default`.%s"
                    (quoted d) avail_text free_hint
              in
              raise (Route_refused msg)
          | None ->
              if unnamed_walks_free table then resolve_unnamed_free table ~search_type:Image
              else if empty_permitted then raise (Route_refused no_permitted_message)
              else if table.permitted <> None && available_providers table = [] then
                raise (Route_refused "No permitted search provider is enabled on this server.")
              else
                raise
                  (Route_refused
                     (Printf.sprintf
                        "No default image provider is configured; pass `provider` or set `[search] \
                         image_default`. Available image providers: %s."
                        avail_text))))

let resolve_search table ?mode ?(search_type = Web) requested =
  match mode with
  | Some Free -> resolve_free_mode table ~search_type
  | None -> (
      match search_type with
      | Image -> resolve_image_search table requested
      | Web -> (
          let available = available_providers table in
          let enabled = format_available available in
          let empty_permitted = table.permitted = Some [] in
          match requested with
          | None -> (
              match table.default with
              | None ->
                  if unnamed_walks_free table then resolve_unnamed_free table ~search_type:Web
                  else if empty_permitted then raise (Route_refused no_permitted_message)
                  else if table.permitted <> None && available = [] then
                    raise (Route_refused "No permitted search provider is enabled on this server.")
                  else
                    raise
                      (Route_refused
                         ("No default provider is configured; pass `provider`. Available: "
                        ^ enabled ^ "."))
              | Some default ->
                  if not (is_permitted table default) then
                    raise (Route_refused (default_not_permitted table default))
                  else default)
          | Some requested ->
              if not (List.mem requested table.providers) then
                begin if empty_permitted || (available = [] && not (is_permitted table requested))
                then raise (Route_refused (not_permitted table requested))
                else if available = [] then
                  raise
                    (Route_refused
                       (Printf.sprintf "Provider %s is not enabled on this server. Available: none."
                          (quoted requested)))
                else
                  let recovery =
                    match table.default with
                    | Some default when is_permitted table default ->
                        "Retry with one of those, or omit `provider` to use the default."
                    | Some _ | None -> "Retry with one of those."
                  in
                  raise
                    (Route_refused
                       (Printf.sprintf
                          "Provider %s is not enabled on this server. Available: %s. %s"
                          (quoted requested) enabled recovery))
                end
              else if not (is_permitted table requested) then
                raise (Route_refused (not_permitted table requested))
              else requested))

let fallback_rungs ?(search_type = Web) table ~ladder ~tried ~gated =
  List.map
    (fun name ->
      let status =
        if name = tried || not (List.mem name table.providers) then Skip
        else if not (is_capable table search_type name) then Incapable
        else if not (is_permitted table name) then Unpermitted
        else if List.mem name gated then Open
        else Candidate
      in
      { name; status })
    ladder

let fallback_served_notice ~tried ~original_reason ~fallback ~notice =
  let served =
    Printf.sprintf "%s failed (%s); served by %s instead" tried original_reason fallback
  in
  match notice with
  | None -> served
  | Some notice -> if notice = "" then served else served ^ "; " ^ notice

let fallback_exhausted_note ~failed ~mode =
  let fallbacks_note =
    if failed = [] then "" else " Fallbacks also failed: " ^ String.concat ", " failed ^ "."
  in
  let mode_note =
    match mode with
    | Some Free -> " The server was asked for a free-only search, so no paid provider was tried."
    | None -> ""
  in
  fallbacks_note ^ mode_note

let retry_advice ~quota =
  if quota then " Do not retry immediately." else " Retry shortly or try a different phrasing."

let fetch_walk table = List.filter (fun name -> Some name <> table.primary) table.built

let origin table = match table.primary with None -> "local fetch" | Some primary -> primary

let provider_names table = String.concat ", " table.built

let choose_names table = String.concat ", " (fetch_walk table)

let choose_instead table =
  if fetch_walk table = [] then ""
  else
    " Other configured fetch providers: " ^ choose_names table
    ^ ". Retry once with `provider` set to one of those before concluding the page cannot be read."

let not_enabled table requested =
  let listed =
    if table.built = [] then "No other fetch provider is configured on this server."
    else "Available: " ^ provider_names table ^ "."
  in
  let omit =
    match table.primary with
    | None -> "read the page locally"
    | Some _ -> "use this server's default route"
  in
  Printf.sprintf
    "Fetch provider %s is not enabled on this server. %s Retry with one of those, or omit \
     `provider` to %s."
    (quoted requested) listed omit

let empty_notice table ~walked =
  if walked || fetch_walk table = [] then
    "almost no readable text could be extracted (the page may be JavaScript-rendered); try \
     `search` for its content instead"
  else
    let source =
      match table.primary with None -> "the local fetcher" | Some primary -> "`" ^ primary ^ "`"
    in
    "Almost no readable text came back from " ^ source ^ ". Other configured fetch providers: "
    ^ choose_names table
    ^ ". A page that extracts to nothing usually needs a browser, not a second try at the same \
       reader: retry once with `provider` set to one of those before concluding the page has no \
       text."

let refetched_notice table ~reason ~fallback =
  Printf.sprintf "%s failed (%s); refetched via %s" (origin table) reason fallback

let resolve_fetch table requested =
  match requested with
  | None -> None
  | Some requested ->
      if List.mem requested table.built then Some requested
      else raise (Route_refused (not_enabled table requested))
