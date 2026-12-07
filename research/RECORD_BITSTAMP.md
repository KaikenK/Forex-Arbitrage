# Recording Bitstamp quotes

`research/record_bitstamp.py` records Bitstamp's fiat/fiat order books
(`eurusd`, `gbpusd`, and any other fiat/fiat pair Bitstamp lists) alongside the
app's existing Kraken recording. It is a standalone script: it does not import or
modify the app's feed modules and never touches `spot.jsonl`.

## Output

One JSON quote per line, same schema as the app's recorder, in a separate file:

```
research/recordings/<YYYY-MM-DD UTC>/bitstamp.jsonl
```

- `provider` = `bitstamp`, `exchange` = `BITSTAMP`
- `instrument_key` = `bitstamp:eurusd` (one per pair)
- `exchange_ts_ms` = Bitstamp `microtimestamp` / 1000
- `recv_ts_ms` = local `time.time()` in ms
- `depth` = top five bid and ask levels
- The file rolls over to a new date folder at UTC midnight; every line is flushed.

The root is `ARBEX_RECORD_DIR` when that environment variable is set (the same
override the app uses), otherwise `research/recordings`. `--root` wins over both.
Because the file name is `bitstamp.jsonl`, the app's own recorder writing
`spot.jsonl` into the same day folder is unaffected.

## Running it next to the app

Start it in a second terminal; it can run while the server records Kraken.

```powershell
# discover Bitstamp's fiat/fiat pairs, record until Ctrl-C
python -m research.record_bitstamp

# only these pairs, for 20 seconds
python -m research.record_bitstamp --pairs eurusd,gbpusd --duration-s 20

# same recordings root as the app (default already honours ARBEX_RECORD_DIR)
python -m research.record_bitstamp --root research/recordings
```

Options:

| Option | Meaning |
|---|---|
| `--pairs eurusd,gbpusd` | Pairs to record. Default: discovered fiat/fiat pairs, else `eurusd,gbpusd`. |
| `--root PATH` | Recordings root. Default: `ARBEX_RECORD_DIR`, else `research/recordings`. |
| `--duration-s N` | Stop after N seconds. Default: run until interrupted. |
| `--no-discover` | Skip the startup `trading-pairs-info` request and use `--pairs`. |

At startup the script asks
`https://www.bitstamp.net/api/v2/trading-pairs-info/` which fiat/fiat pairs
exist and logs the list. If that request fails it logs a warning and falls back
to `--pairs` (default `eurusd,gbpusd`). With an explicit `--pairs`, that list is
used and any pair not listed as fiat/fiat is called out.

## Network note: VPN

From some networks Bitstamp is blocked: the TCP connection opens but no data is
ever returned. The recorder is built for this and never crashes on network
errors:

- connects with a 15 s timeout;
- reconnects with exponential backoff, capped at 60 s;
- after 30 s with no message it logs a warning saying the connection may be
  blocked and that a VPN may be needed;
- prints a heartbeat every 60 s with lines written per pair and the age of the
  last quote.

If the warning appears and the line counts stay at zero, connect through a VPN
and restart the script. A zero-line run is a valid result to report, not a bug
to work around.

`websockets` is already installed with `uvicorn[standard]`; no new dependency is
needed.

## Tests

No network access:

```powershell
python -m pytest research/tests/test_record_bitstamp.py -q
```
