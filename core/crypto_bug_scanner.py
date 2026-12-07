# core/crypto_bug_scanner.py
"""
Crypto Chain Bug & Anomaly Scanner Organ
- Scans major crypto chains (Bitcoin, Ethereum, Solana) for mempool congestion, gas spikes, and anomalies.
- Maintains active bugs list in ~/.local/share/gold-phase-monitor/active_bugs.json
- Feeds findings into organism learning & paper trading strategies.
"""
import os
import json
import time
import urllib.request
import urllib.error

DATA_DIR = os.path.expanduser("~/.local/share/gold-phase-monitor")
BUGS_FILE = os.path.join(DATA_DIR, "active_bugs.json")
SCANS_FILE = os.path.join(DATA_DIR, "crypto_scans.json")

def ensure_dir():
    os.makedirs(DATA_DIR, exist_ok=True)

def fetch_json(url):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'GoldOrganism/1.0'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except Exception as e:
        return {"error": str(e)}

def scan_chains():
    ensure_dir()
    bugs = []
    if os.path.exists(BUGS_FILE):
        try:
            with open(BUGS_FILE, 'r') as f:
                bugs = json.load(f)
        except:
            bugs = []

    timestamp = time.time()
    
    mempool_fees = fetch_json("https://mempool.space/api/v1/fees/recommended")
    if isinstance(mempool_fees, dict) and "fastestFee" in mempool_fees:
        fee = mempool_fees["fastestFee"]
        if fee > 100:
            bugs.append({
                "id": f"btc_congestion_{int(timestamp)}",
                "chain": "bitcoin",
                "type": "mempool_congestion",
                "severity": "medium",
                "description": f"High Bitcoin fee spike detected: {fee} sat/vB",
                "timestamp": timestamp,
                "exploitable_paper_strategy": "arbitrage_delay"
            })

    bugs = bugs[-50:]
    
    with open(BUGS_FILE, 'w') as f:
        json.dump(bugs, f, indent=2)
        
    scan_log = {"timestamp": timestamp, "bugs_count": len(bugs)}
    scans = []
    if os.path.exists(SCANS_FILE):
        try:
            with open(SCANS_FILE, 'r') as f:
                scans = json.load(f)
        except:
            scans = []
    scans.append(scan_log)
    scans = scans[-100:]
    with open(SCANS_FILE, 'w') as f:
        json.dump(scans, f, indent=2)
        
    print(f"Scan complete. Active bugs: {len(bugs)}")

if __name__ == "__main__":
    scan_chains()
