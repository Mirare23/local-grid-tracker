"""Thread-safe JSON-file storage for scans (data/scans/<id>.json)."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Dict, List, Optional


class ScanStore:
    def __init__(self, folder: Path):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.scans: Dict[str, Dict] = {}
        for f in sorted(self.folder.glob("*.json")):
            try:
                scan = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            # A scan that was running when the server stopped cannot resume.
            if scan.get("status") == "running":
                scan["status"] = "interrupted"
                for p in scan.get("points", []):
                    if p.get("status") in ("pending", "running"):
                        p["status"] = "cancelled"
                self._write(scan)
            self.scans[scan["id"]] = scan

    def _write(self, scan: Dict) -> None:
        path = self.folder / f"{scan['id']}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def create(self, scan: Dict) -> None:
        with self.lock:
            self.scans[scan["id"]] = scan
            self._write(scan)

    def get(self, scan_id: str) -> Optional[Dict]:
        with self.lock:
            s = self.scans.get(scan_id)
            return copy.deepcopy(s) if s else None

    def update(self, scan_id: str, **fields) -> None:
        with self.lock:
            s = self.scans[scan_id]
            s.update(fields)
            self._write(s)

    def update_point(self, scan_id: str, index: int, **fields) -> None:
        with self.lock:
            s = self.scans[scan_id]
            s["points"][index].update(fields)
            self._write(s)

    def list(self) -> List[Dict]:
        with self.lock:
            out = []
            for s in self.scans.values():
                p = s["params"]
                out.append({
                    "id": s["id"], "created_at": s["created_at"], "status": s["status"],
                    "business": p["business"], "keyword": p["keyword"],
                    "grid_size": p["grid_size"], "mode": s.get("mode"),
                })
            return sorted(out, key=lambda x: x["created_at"], reverse=True)
