# Lab Gateway – analyzers → ERPNext

| File | What it does |
|---|---|
| `lab_gateway.py` | The service. Reads `config.json`, opens one TCP port per analyzer, logs, stores and sends results. **The only file you run.** |
| `config.example.json` → `config.json` | Connection settings only: ERPNext URL/login, `mode` (api/legacy), analyzers, ports, allowed IPs. Test codes live in ERPNext (Lab Analyzer → Test Codes). |
| `drivers/beckman_au.py` | Understands the Beckman AU protocol (AU480/AU680/AU400/AU640/AU5800). |
| `drivers/__init__.py` | List of available drivers. New protocol (ASTM, HL7) = new file here. |
| `erp_sender.py` | Writes results into Lab Result (shared by all analyzers). |
| `install_service.bat` / `uninstall_service.bat` | Install/remove the Windows service (needs `nssm.exe` in this folder). |

## First setup on a PC
1. `git clone https://github.com/Rasiintech/lab_gateway.git C:\LabGateway`
2. `copy config.example.json config.json` and fill in `url`, `api_key`, `api_secret` (config.json is never committed).
3. `python -m pip install -r requirements.txt`
4. Update later with `git pull`, then restart the service.

## Commands
- Test by hand: `python lab_gateway.py`
- Check test mapping: `python lab_gateway.py --check-mapping AU480`
- Production: right-click `install_service.bat` → Run as administrator.
- Service control: `services.msc` → "Lab Gateway", or `nssm restart LabGateway`.

## Adding another analyzer
1. Same protocol family (e.g. another AU): copy the AU480 block in `config.json`, new `name`, `listen_port`, `allowed_ips`. Create a Lab Analyzer with the same name in ERPNext and enter its test codes there.
2. New protocol family: add a driver in `drivers/`, then step 1 with `"driver": "<new>"`.
3. Open the new port in the firewall (add it in `install_service.bat` and re-run it).

## Logs and data
- `logs/gateway.log`: what happened (one file per day, 30 days kept)
- `logs/AU480_raw.log`: every byte received (90 days kept)
- `data/AU480_results_YYYY-MM.jsonl`: every parsed sample
- `data/pending.jsonl`: samples waiting for ERPNext (sent automatically when it is back)
- `data/failed.jsonl`: samples ERPNext rejected (error in gateway.log); fix the cause, then resend
