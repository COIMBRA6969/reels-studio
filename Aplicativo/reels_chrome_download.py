"""Conservative broker for a download explicitly started by the user in Chrome.

ChromeDownload(link, user_initiated=True).find() reads only recent rows from
History.downloads / downloads_url_chains, through a read-only SQLite connection.
It does not launch/control Chrome, read cookies/passwords/browsing-history rows,
copy History, or open/analyze media contents. It never picks the newest file in
Downloads. Origin metadata is not proof of a user's gesture: the host must set
user_initiated=True only after its explicit 'Usar download do Chrome' action.

No match, uncertain profiles, locks, opaque/blob URLs or ambiguity return None.
Many Instagram saves do not expose enough metadata; a manual file picker remains
necessary. Returned files belong to the user and must never be moved/deleted.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Event
import time
from urllib.parse import unquote, urlsplit, urlunsplit


WINDOWS_EPOCH_OFFSET = 11644473600
MAX_BYTES = 160 * 1024 * 1024
MAX_RECENT_ROWS = 128
MAX_PROFILES = 16
MAX_CHAIN = 32
STABLE_SECONDS = 0.5
INSTAGRAM_HOSTS = frozenset({"instagram.com", "www.instagram.com", "m.instagram.com"})
REQUIRED_COLUMNS = frozenset({
    "id", "current_path", "target_path", "start_time", "end_time", "state", "danger_type",
    "interrupt_reason", "received_bytes", "total_bytes", "transient", "by_ext_id", "tab_url", "referrer",
})


def _web_url(value):
    if not isinstance(value, str) or not value or len(value) > 8192:
        return None
    if "\\" in value or any(ord(char) < 33 or ord(char) == 127 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (parsed.scheme.lower() != "https" or not host or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None):
            return None
        return parsed, host
    except (ValueError, UnicodeError):
        return None


def _identity(value):
    found = _web_url(value)
    if found is None:
        return None
    parsed, host = found
    if host in INSTAGRAM_HOSTS:
        match = re.fullmatch(r"/reels?/([A-Za-z0-9_-]{3,128})/?", parsed.path)
        return ("ig", match.group(1)) if match else None
    if Path(unquote(parsed.path)).suffix.lower() in {".mp4", ".mov"}:
        return "url", urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
    return None


def _instagram_codes(value: str) -> set[str]:
    # Nested redirect parameters can reveal a conflicting Reel, but can never
    # positively establish a match. Only the actual chain/tab URL does that.
    codes = set()
    for _ in range(3):
        codes.update(re.findall(
            r"https?://(?:(?:www|m)\.)?instagram\.com/reels?/([A-Za-z0-9_-]{3,128})(?:[/?#&]|$)",
            value, flags=re.IGNORECASE))
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return codes


def _is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _chrome_time(seconds: float) -> int:
    return int((seconds + WINDOWS_EPOCH_OFFSET) * 1_000_000)


def _authorizer(action, first, second, database, source):
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if first in {"downloads", "downloads_url_chains"} else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        return (sqlite3.SQLITE_OK if first == "table_info" and second in {"downloads", "downloads_url_chains"}
                else sqlite3.SQLITE_DENY)
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION}:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class ChromeDownload:
    def __init__(self, link: str, *, started_at: float | None = None,
                 user_data_dir: Path | None = None, user_initiated: bool = False, report=None):
        self.requested = _identity(link)
        self.started_at = time.time() if started_at is None else started_at
        self.user_data_dir = (Path(user_data_dir) if user_data_dir is not None else
                              Path(os.environ["LOCALAPPDATA"]) / "Google" / "Chrome" / "User Data"
                              if os.environ.get("LOCALAPPDATA") else None)
        self.user_initiated = user_initiated is True
        self.report = report
        self.reason = "Aguardando um download iniciado por você no Chrome."
        self._stable = None
        self._stable_since = 0.0

    def _reason(self, text: str) -> None:
        if text != self.reason:
            self.reason = text
            if self.report is not None:
                try:
                    self.report(text)
                except Exception:
                    pass

    def _histories(self) -> list[Path]:
        root = self.user_data_dir
        if root is None or not root.is_dir() or _is_link(root):
            return []
        histories = []
        for profile in root.iterdir():
            if profile.is_dir():
                history = profile / "History"
                if history.exists():
                    if _is_link(profile) or _is_link(history) or not history.is_file():
                        raise OSError("Uncertain Chrome profile.")
                    histories.append(history)
        if len(histories) > MAX_PROFILES:
            raise OSError("Too many uncertain Chrome profiles.")
        return sorted(histories)

    def _recent(self, history: Path, deadline: float) -> list[dict]:
        # Do not let SQLite create a missing shared-memory file for a live WAL.
        wal = Path(str(history) + "-wal")
        if wal.exists() and wal.stat().st_size and not Path(str(history) + "-shm").is_file():
            raise OSError("Read-only WAL metadata unavailable.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        connection = sqlite3.connect(history.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=min(.08, remaining))
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.set_authorizer(_authorizer)
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 500)
            connection.execute("BEGIN")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(downloads)")}
            chain_columns = {row[1] for row in connection.execute("PRAGMA table_info(downloads_url_chains)")}
            if not REQUIRED_COLUMNS <= columns or not {"id", "chain_index", "url"} <= chain_columns:
                raise sqlite3.DatabaseError("Incomplete download metadata schema.")
            fields = ["id", "current_path", "target_path", "start_time", "end_time", "state", "danger_type",
                      "interrupt_reason", "received_bytes", "total_bytes", "transient", "by_ext_id", "tab_url", "referrer"]
            for optional in ("tab_referrer_url", "by_web_app_id"):
                if optional in columns:
                    fields.append(optional)
            statement = ("SELECT " + ",".join(fields) + " FROM downloads WHERE start_time>=? AND start_time<=? "
                         "ORDER BY start_time DESC LIMIT ?")
            rows = connection.execute(statement, (_chrome_time(self.started_at), _chrome_time(time.time()),
                                                  MAX_RECENT_ROWS + 1)).fetchall()
            if len(rows) > MAX_RECENT_ROWS:
                raise sqlite3.DatabaseError("Too many recent downloads to correlate safely.")
            records = {row[0]: dict(zip(fields, row)) for row in rows}
            for record in records.values():
                record["chain"] = []
            if records:
                placeholders = ",".join("?" for _ in records)
                chains = connection.execute(
                    "SELECT id,chain_index,url FROM downloads_url_chains WHERE id IN (" + placeholders +
                    ") ORDER BY id,chain_index", tuple(records)).fetchmany(MAX_RECENT_ROWS * MAX_CHAIN + 1)
                if len(chains) > MAX_RECENT_ROWS * MAX_CHAIN:
                    raise sqlite3.DatabaseError("Too many redirect records.")
                for row_id, index, url in chains:
                    record = records[row_id]
                    if index != len(record["chain"]) or index >= MAX_CHAIN:
                        record["invalid_chain"] = True
                    record["chain"].append(url)
            return list(records.values())
        finally:
            connection.close()

    def _origin_matches(self, record: dict) -> bool:
        chain = record["chain"]
        if record.get("invalid_chain") or not chain or any(_web_url(url) is None for url in chain):
            return False
        tab = record.get("tab_url", "")
        if not (any(_identity(url) == self.requested for url in chain) or _identity(tab) == self.requested):
            return False
        metadata = [*chain, tab, record.get("referrer", ""), record.get("tab_referrer_url", "")]
        if any(not isinstance(url, str) or len(url) > 8192 for url in metadata):
            return False
        if self.requested[0] == "ig":
            codes = set().union(*(_instagram_codes(url) for url in metadata))
            if codes - {self.requested[1]}:
                return False
        return True

    def _completed_path(self, record: dict):
        for field in ("state", "danger_type", "interrupt_reason", "transient", "received_bytes", "total_bytes"):
            if type(record.get(field)) is not int:
                return None
        if (record["state"] != 1 or record["danger_type"] != 0 or record["interrupt_reason"] != 0
                or record["transient"] != 0 or record["by_ext_id"] or record.get("by_web_app_id", "")):
            return None
        size = record["received_bytes"]
        if not 0 < size <= MAX_BYTES or record["total_bytes"] != size:
            return None
        if (type(record["start_time"]) is not int or type(record["end_time"]) is not int
                or not _chrome_time(self.started_at) <= record["start_time"] <= record["end_time"] <= _chrome_time(time.time())):
            return None
        current, target = record["current_path"], record["target_path"]
        if not isinstance(current, str) or not isinstance(target, str) or not current or not target:
            return None
        if current.startswith("\\\\") or target.startswith("\\\\") or "\0" in current + target:
            return None
        path = Path(target)
        if (not path.is_absolute() or path.suffix.lower() not in {".mp4", ".mov"}
                or os.path.normcase(os.path.abspath(current)) != os.path.normcase(os.path.abspath(target))):
            return None
        # This is the first access to the candidate media's filesystem metadata.
        # Unrelated download paths have not been opened, inspected or stat'ed.
        if _is_link(path):
            return None
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return None
        resolved = path.resolve(strict=True)
        fingerprint = (str(resolved), info.st_size, info.st_mtime_ns, info.st_ino)
        return resolved, fingerprint

    def find(self) -> Path | None:
        """One short read-only scan; never opens Chrome or waits for a download."""
        return self._find(time.monotonic() + 2.0)

    def _find(self, deadline: float) -> Path | None:
        if not self.user_initiated:
            self._reason("Use este recurso somente depois de iniciar o salvamento do vídeo no Chrome.")
            return None
        if (self.requested is None or type(self.started_at) not in (int, float)
                or not math.isfinite(self.started_at) or self.started_at > time.time() or self.started_at < time.time() - 120):
            self._reason("A espera deste download expirou ou o link não pode ser correlacionado.")
            return None
        try:
            histories = self._histories()
            if not histories:
                self._reason("O Chrome não disponibilizou metadados de Downloads. Escolha o vídeo salvo.")
                return None
            candidates = []
            for history in histories:
                for record in self._recent(history, deadline):
                    if self._origin_matches(record):
                        completed = self._completed_path(record)
                        if completed is not None:
                            candidates.append(completed)
            if len(candidates) != 1:
                self._stable = None
                self._reason("Ainda não há um único download concluído e vinculado exatamente a esta referência.")
                return None
            path, fingerprint = candidates[0]
            if fingerprint != self._stable:
                self._stable, self._stable_since = fingerprint, time.monotonic()
                self._reason("O download correspondente apareceu. Confirmando que o arquivo terminou de gravar…")
                return None
            if time.monotonic() - self._stable_since < STABLE_SECONDS:
                return None
            self._reason("Download do Chrome correspondente à referência encontrado.")
            return path
        except (OSError, ValueError, TypeError, sqlite3.Error, TimeoutError):
            self._stable = None
            self._reason("O Chrome não liberou metadados suficientes para confirmar este download. Escolha o vídeo salvo.")
            return None

    def wait(self, timeout: float = 120.0, *, cancellation_event: Event | None = None,
             poll_interval: float = 1.0) -> Path | None:
        """Optional background polling; cancellation never changes browser/files."""
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout < 0:
            return None
        if type(poll_interval) not in (int, float) or not math.isfinite(poll_interval) or poll_interval <= 0:
            return None
        cancel = cancellation_event or Event()
        deadline = min(time.monotonic() + min(timeout, 120.0),
                       time.monotonic() + max(0.0, 120.0 - (time.time() - self.started_at)))
        while not cancel.is_set() and time.monotonic() <= deadline:
            found = self._find(deadline)
            if found is not None:
                return found
            if cancel.wait(min(poll_interval, max(0.0, deadline - time.monotonic()))):
                break
        return None
