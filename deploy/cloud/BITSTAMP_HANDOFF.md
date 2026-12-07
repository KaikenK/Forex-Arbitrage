# Handoff: cloud data pull and Bitstamp recorder on the Azure server

For the teammate who holds the Arbex cloud server (the laptop with `deploy\cloud\laptop\host.txt` and the key `%USERPROFILE%\.ssh\arbex_azure`).

**Deadline:** the data must reach Dhruv by **8 Dec, 18:00 IST**. The paper is due at ICMLT on 10 Dec.

**Why:** reviewers pointed out that TrueFX prices cannot be traded, so a Kraken–TrueFX "gap" is not a real arbitrage. The fix is to compare Kraken with venues whose prices can be traded: Bitstamp live and Dukascopy history. This is logged in `research/RESEARCH_TRACKER.md` as C46.

You need two files from Dhruv. Save both in one folder, for example `C:\arbex_handoff\`:
- `record_bitstamp.py` (from `research/record_bitstamp.py`)
- `arbex-bitstamp.service` (from `deploy/cloud/arbex-bitstamp.service`)

Run all commands below in **PowerShell**, from the repo folder on your laptop.

---

## Part 1: Check the server is alive (2 min)

```powershell
deploy\cloud\laptop\cloud_status.bat
```

The status must show `arbex-backend` and `arbex-semantic` as **active (running)**. If the server is stopped or the Azure credit has run out, tell Dhruv now and do Part 2 only for the data you already pulled.

## Part 2: Send the recorded data (most important)

1. Pull everything new from the server:
   ```powershell
   deploy\cloud\laptop\cloud_pull.bat
   ```
   This copies the recordings, shadow rows, prediction log and calendar archive into `%USERPROFILE%\arbex\cloud_data\`.
2. Check that the day **2026-11-26** is there with both files:
   ```powershell
   Get-ChildItem $env:USERPROFILE\arbex\cloud_data\recordings\2026-11-26
   ```
   You should see `spot.jsonl` and `opportunities.jsonl`.
3. Zip the whole folder:
   ```powershell
   Compress-Archive -Path $env:USERPROFILE\arbex\cloud_data\* -DestinationPath $env:USERPROFILE\Desktop\arbex_cloud_data.zip -Force
   ```
4. Upload the zip to Google Drive (or similar) and send Dhruv the link. Do not send the SSH key or `host.txt`.

## Part 3: Install the Bitstamp recorder on the server (10 min)

This adds **one new, separate service**. Do **not** change `/opt/arbex/app`, which is the pinned research code. Do **not** restart `arbex-backend` or `arbex-semantic`.

1. Copy the two files to the server. Replace `C:\arbex_handoff` if you saved them elsewhere:
   ```powershell
   $T = (Get-Content deploy\cloud\laptop\host.txt -Raw).Trim()
   $K = "$env:USERPROFILE\.ssh\arbex_azure"
   scp -i $K C:\arbex_handoff\record_bitstamp.py C:\arbex_handoff\arbex-bitstamp.service "${T}:/tmp/"
   ```
2. Open a shell on the server:
   ```powershell
   deploy\cloud\laptop\cloud.ps1 ssh
   ```
   If PowerShell refuses to run the script, use `powershell -ExecutionPolicy Bypass -File deploy\cloud\laptop\cloud.ps1 ssh`.
3. On the server, run these lines one at a time:
   ```bash
   sudo mkdir -p /opt/arbex/bitstamp /var/lib/arbex/bitstamp
   sudo install -o root -g root -m 0644 /tmp/record_bitstamp.py /opt/arbex/bitstamp/record_bitstamp.py
   sudo chown arbex:arbex /var/lib/arbex/bitstamp
   /opt/arbex/venv/bin/python -c "import websockets; print('websockets', websockets.__version__)"
   ```
   The last line must print a version. If it fails, stop and tell Dhruv. Do not install anything.
4. Test for 20 seconds:
   ```bash
   sudo -u arbex /opt/arbex/venv/bin/python /opt/arbex/bitstamp/record_bitstamp.py --root /var/lib/arbex/bitstamp --duration-s 20
   wc -l /var/lib/arbex/bitstamp/$(date -u +%F)/bitstamp.jsonl
   ```
   The line count must be above 0, normally 30 to 60. A warning that the pair list could not be fetched is fine.
5. Install and start the service:
   ```bash
   sudo install -o root -g root -m 0644 /tmp/arbex-bitstamp.service /etc/systemd/system/arbex-bitstamp.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now arbex-bitstamp
   sudo systemctl --no-pager status arbex-bitstamp
   ```
   The status must show **active (running)**.
6. Check that the file grows. Run this twice, about 1 minute apart:
   ```bash
   wc -l /var/lib/arbex/bitstamp/$(date -u +%F)/bitstamp.jsonl
   ```
7. Check that nothing went into the research recordings folder. This must print nothing:
   ```bash
   ls /var/lib/arbex/recordings/*/bitstamp.jsonl 2>/dev/null
   ```
8. Note the exact time of step 5 (IST) and send it to Dhruv for the tracker.

## Part 4: Pull the Bitstamp data (on 8 Dec, and again before the deadline if asked)

Run this on your laptop in PowerShell:

```powershell
$T = (Get-Content deploy\cloud\laptop\host.txt -Raw).Trim()
$K = "$env:USERPROFILE\.ssh\arbex_azure"
scp -i $K -C -r "${T}:/var/lib/arbex/bitstamp" $env:USERPROFILE\arbex\cloud_data\
```

Then pull the recordings again (`cloud_pull.bat`), zip `%USERPROFILE%\arbex\cloud_data\` as in Part 2, and send the new link.

## If something goes wrong

- **Logs:** `sudo journalctl -u arbex-bitstamp -n 50 --no-pager`
- **Stop only the Bitstamp recorder:** `sudo systemctl disable --now arbex-bitstamp`. This does not affect the other services.
- **Repeated "no message for 30 s" warnings:** the server cannot reach Bitstamp. Stop the recorder and tell Dhruv.
- **Never** edit files under `/opt/arbex/app` or `/etc/arbex/`, and never restart `arbex-backend` or `arbex-semantic`.

## Send back to Dhruv

1. The Drive link to `arbex_cloud_data.zip` (Part 2, and again after Part 4).
2. The output of Part 1 (`cloud_status`).
3. The start time from Part 3 step 8, and the two line counts from step 6.
