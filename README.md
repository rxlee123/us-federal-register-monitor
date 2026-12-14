# US Federal Register & Rulemaking Monitor

**[Run Live on Apify Store](https://apify.com/rannyx/us-federal-register-monitor)**

[apify_monitor_client.py](https://gist.github.com/rxlee123/dc73348be760a32b989b89b13afc5f38) — zero-dependency diff alerts for all five live monitors.

Use the [Apify PPE cost calculator](https://rxlee123.github.io/tools/apify-ppe-roi-calculator.html) to estimate monthly fees from documents per run and your schedule.

Find rules, proposed rules, notices and presidential documents through the [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1). No Federal Register API key is needed.

## Example

Find up to ten recent SEC proposals with open comment deadlines.

```json
{
  "agencies": ["securities-and-exchange-commission"],
  "documentTypes": ["PRORULE"],
  "commentOpenOnly": true,
  "includeFullDetails": true,
  "maxResults": 10
}
```

`query` searches full text. `agencies` accepts agency slugs. `documentTypes` defaults to all four codes (`RULE`, `PRORULE`, `NOTICE`, `PRESDOCU`). `publishedAfter` and `publishedBefore` are inclusive YYYY-MM-DD dates. `maxResults` accepts 1–500 and defaults to 25.

`commentOpenOnly` uses the reported closing date, including today in US Eastern time. Check the source for submission hours and instructions. `significantOnly` uses the Federal Register's EO 12866 flag, which includes actions beyond economically significant rules. Both filters default to false.

## Results

Each dataset row contains `documentNumber`, `title`, `type`, `agencies`, `abstract`, `publishedOn`, `htmlUrl`, `pdfUrl`, `significant` and `commentsCloseOn`. `includeFullDetails` defaults to true and adds one API request per document for `cfrReferences`, `docketIds`, `regulationIdNumbers`, `effectiveOn` and `commentUrl`. `detailAvailable` records whether enrichment succeeded. Missing values appear as null or empty lists. Requests retry transient failures before failing the run.

Schedule repeated runs with Apify and use `documentNumber` as an upsert key in n8n or your own database. Results are newest first. Each run deduplicates its own rows. Verify legal deadlines and text with the official edition linked through `pdfUrl`.

The Apify Store price is $0.003 per document (`document-fetched`). Local and non-PPE runs skip event charges.

## Development

Use Python 3.12 in a virtual environment. Run `pip install -r requirements.txt pytest` and `python -m pytest -q`. For a live local run, save the JSON input as `storage/key_value_stores/default/INPUT.json` and run `python -m src.main`. Read the rows in `storage/datasets/default/`.

MIT license applies to the code. This project is independent of the US government.


Project site: https://rxlee123.github.io/
