# Falcrest Air policies (invented)

Every document here is invented for the Reroute Copilot demo. Falcrest Air does not exist.

Each file has front matter (`doc_id`, `title`, `version`, `effective_from`, optional
`effective_to`) and numbered sections (`## 3. Title`). Ingestion stores one row per section,
cited as `DOC-vN#S`, for example `HOTEL-v2#4`.

`hotels-and-meals-v1.md` is superseded by `hotels-and-meals-v2.md` from 2027-01-01. It is
kept so retrieval can show that a policy out of effect on the disruption date is filtered out.
