#!/usr/bin/env python3

from __future__ import annotations
"""Agentic AI collaborator untuk jobapply — Task 3.

KONSEP
------
GitHub Actions TIDAK bisa menjalankan Ollama secara gratis dengan model
besar (runner ephemeral, tanpa GPU, timeout). Karena itu agent berjalan di
**Google Colab / Kaggle Notebook** (gratis + GPU) yang menyediakan endpoint
Ollama, sementara repo ini hanya menjadi KLIEN:

    [GitHub Actions]                       [Colab / Kaggle]
    python -m ooccupy_engine.jobapply      Ollama serve :11434
      agent --digest-file ...   ---HTTP--->  + tunnel publik (cloudflared/ngrok)
                                             + token bearer (AGENT_TOKEN)

Agent memakai pola ReAct sederhana: setiap packet pekerjaan dikirim ke LLM
dengan daftar TOOLS; LLM menjawab satu aksi JSON per langkah sampai ia
memanggil ``finish``. Default Aman:

* ``dry_run=True``  → tidak ada submit/applied yang ditulis (default INI
  ``agent_dry_run = true``).
* Submit sungguhan butuh DUA kunci sekaligus: env
  ``JOBAPPLY_AGENT_ALLOW_SUBMIT=true`` DAN ``dry_run=False``. Ini disengaja
  supaya pipeline tidak pernah mengirim lamaran diam-diam.

TOOLS yang bisa dipanggil LLM
-----------------------------
* ``list_packets()``            — ringkasan packet hasil planning run.
* ``get_packet(job_id)``        — detail satu packet (cover letter, dsb).
* ``score_fit(job_id)``         — heuristik lokal kelayakan (0-100).
* ``mark_applied(job_id)``      — tracker.applied (hanya bila submit aktif).
* ``mark_skipped(job_id, why)`` — tracker.skipped + alasan dicatat.
* ``open_apply_url(job_id)``    — validasi URL apply + cek jangkauan HTTP.
* ``persist_status(job_id, st)``— tulis status ke Neon (bila DB tersedia).
* ``finish(summary)``           — akhiri loop dengan ringkasan.

SETUP COLOB/KAGGLE (ringkas, lihat juga jobapply/README.md):
  1. !curl -fsSL https://ollama.com/install.sh | sh
  2. !ollama pull llama3.1 &  (atau qwen2.5:7b-instruct)
  3. !pip install pyngrok -q  lalu bangun tunnel ke localhost:11434
  4. Salin URL publik → simpan sebagai secret ``JOBAPPLY_AGENT_ENDPOINT``
     dan token → ``JOBAPPLY_AGENT_TOKEN`` di GitHub.
Endpoint yang dikenali klien: ``/api/chat`` (format Ollama) ATAU
``/v1/chat/completions`` (format OpenAI-compatible, mis. llama.cpp server).
"""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, MasterofRay/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-18"
__modified__   = "2026-12-18"

import json
import re
import sys
import time
from dataclasses        import dataclass, field
from pathlib            import Path
from typing             import Any, Callable, Sequence

import httpx

from ..configs          import logger
from ..configs.jobapplyconf import JobApplySettings
from .models            import ApplicationPlan
from .tracking          import ApplicationTracker


# ---------------------------------------------------------------------------
# Konfigurasi runtime agent
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class AgentConfig:
    """Parameter runtime satu sesi agen (sudah digabung dari Settings/CLI)."""

    endpoint      : str
    model         : str = "llama3.1"
    token         : str = ""
    timeout_sec   : float = 60.0
    max_steps     : int = 8
    dry_run       : bool = True
    allow_submit  : bool = False          # env JOBAPPLY_AGENT_ALLOW_SUBMIT

    @property
    def submit_enabled(self) -> bool:
        """Submit nyata HANYA saat dry_run mati DAN allow_submit dinyalakan."""
        return (not self.dry_run) and self.allow_submit

    @classmethod
    def from_settings(cls, s: JobApplySettings, *,
                      dry_run: bool | None = None,
                      max_steps: int | None = None) -> "AgentConfig":
        return cls(
            endpoint     = s.agent_endpoint,
            model        = s.agent_model,
            token        = s.agent_token,
            timeout_sec  = s.agent_timeout_sec,
            max_steps    = max_steps if max_steps is not None else s.agent_max_steps,
            dry_run      = s.agent_dry_run if dry_run is None else dry_run,
            allow_submit = _env_flag("JOBAPPLY_AGENT_ALLOW_SUBMIT"),
        )


def _env_flag(name: str) -> bool:
    return os_bool(os_getenv(name))


def os_getenv(name: str) -> str:
    import os
    return os.getenv(name, "").strip()


def os_bool(raw: str) -> bool:
    return raw.casefold() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# Transpor LLM (Ollama native / OpenAI-compatible)
# ---------------------------------------------------------------------------
class AgentLLMError(RuntimeError):
    """Gagal menghubungi atau mengurai respons endpoint agent."""


class OllamaClient:
    """Klien HTTP minimal untuk server Ollama yang ditunnel keluar.

    Mendukung dua bentuk endpoint:
      * ``POST {base}/api/chat``        — Ollama native.
      * ``POST {base}/v1/chat/completions`` — OpenAI-compatible.
    Deteksi otomatis: bila path sudah berakhiran ``/chat`` atau
    ``/completions`` dipakai apa adanya, selain itu ``/api/chat`` dicoba
    lebih dulu dan fallback ke format OpenAI bila 404.
    """

    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg
        base = cfg.endpoint.rstrip("/")
        headers = {"Content-Type": "application/json"}
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        self._client = httpx.Client(headers=headers, timeout=cfg.timeout_sec)
        self._explicit_suffix = base.endswith("/chat") or base.endswith("/completions")
        self._base = base
        self._prefer_openai = base.endswith("/v1") or base.endswith("/completions")

    def chat(self, messages: list[dict[str, str]]) -> str:
        """Kirim riwayat pesan, balikan konten teks respons (plain string)."""
        attempts: list[tuple[str, dict[str, Any]]] = []
        ollama_payload = {"model": self.cfg.model,
                          "messages": messages,
                          "stream": False,
                          "options": {"temperature": 0.2}}
        openai_payload = {"model": self.cfg.model,
                          "messages": messages,
                          "temperature": 0.2}
        if self._prefer_openai:
            attempts = [(f"{self._base}/chat/completions"
                         if self._base.endswith("/v1")
                         else self._base, openai_payload),
                        (f"{self._base}/api/chat" if not self._explicit_suffix
                         else self._base, ollama_payload)]
        else:
            attempts = [(f"{self._base}/api/chat", ollama_payload),
                        (f"{self._base}/v1/chat/completions", openai_payload)]

        last_error: Exception | None = None
        for url, payload in attempts:
            use_openai = "temperature" in payload
            try:
                resp = self._client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning("Agent endpoint %s unreachable: %s", url, exc)
                continue
            if resp.status_code == 404:
                last_error = AgentLLMError(f"404 from {url}")
                continue
            if resp.status_code >= 400:
                last_error = AgentLLMError(
                    f"HTTP {resp.status_code} from {url}: {resp.text[:200]}")
                continue
            try:
                data = resp.json()
            except ValueError as exc:
                last_error = exc
                continue
            content = _extract_content(data, openai_shape=use_openai)
            if content:
                return content
            last_error = AgentLLMError(f"Empty completion from {url}")
        raise AgentLLMError(f"All agent transports failed: {last_error}")

    def close(self) -> None:
        self._client.close()


def _extract_content(data: dict[str, Any], *, openai_shape: bool) -> str:
    if openai_shape:
        try:
            return str(data["choices"][0]["message"]["content"]) or ""
        except (KeyError, IndexError, TypeError):
            return ""
    message = data.get("message") or {}
    return str(message.get("content", "") or data.get("response", ""))


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ToolResult:
    ok    : bool
    value : Any


class JobAgent:
    """Loop ReAct: kirim konteks packet → LLM memilih tool → jalankan → ulang.

    PARAMS
      plan       : ApplicationPlan hasil ``plan_applications`` (diisi lewat
                   ``load_plan`` dari artifacts, bukan argumen ctor).
      tracker    : ApplicationTracker yang sama dipakai CLI (persist bersama).
      settings   : JobApplySettings (DB url, CV text, dsb).
      llm        : transport; injactable untuk test (duck-typed ``chat``).
    OUTPUT
      ``run()`` mengembalikan dict summary JSON-able:
        {"steps": n, "actions": [...], "applied": [...], "skipped": [...],
         "finished": bool, "summary": str, "error": str|None}
    """

    SYSTEM_PROMPT = (
        "You are the OOccupy job-application agent. You work on ONE packet "
        "per step. Reply with EXACTLY one JSON object, no prose, shaped: "
        '{"thought": "<short reasoning>", "tool": "<name>", "args": {...}}. '
        "Available tools: "
        "list_packets(), get_packet(job_id), score_fit(job_id), "
        "mark_applied(job_id), mark_skipped(job_id, reason), "
        "open_apply_url(job_id), persist_status(job_id, status), "
        "finish(summary). "
        "Policy: skip low-quality packets with a reason; only mark_applied "
        "when the packet has an application/job URL and a cover letter. "
        "Always end with finish."
    )

    def __init__(self, *,
                 tracker: ApplicationTracker,
                 settings: JobApplySettings,
                 config: AgentConfig,
                 llm: OllamaClient | Any | None = None) -> None:
        self.tracker   = tracker
        self.settings  = settings
        self.config    = config
        self.llm       = llm or OllamaClient(config)
        self.packets   : list[dict[str, Any]] = []
        self.actions   : list[dict[str, Any]] = []
        self.notes     : list[str] = []
        self._history  : list[dict[str, str]] = []

    # -- context loading ---------------------------------------------------
    def load_plan(self, plan: ApplicationPlan) -> None:
        """Konversi packet jadi dict ringkas yang dilihat LLM."""
        self.packets = [
            {
                "job_id"           : p.job_id,
                "title"            : p.title,
                "company"          : p.company,
                "score"            : p.score,
                "source"           : p.source,
                "job_url"          : p.job_url,
                "application_url"  : p.application_url,
                "has_cover_letter" : bool(p.cover_letter),
                "cover_preview"    : (p.cover_letter[:200] + "...")
                                     if len(p.cover_letter) > 200 else p.cover_letter,
            }
            for p in plan.packets
        ]

    @classmethod
    def from_plan(cls, plan: ApplicationPlan, *,
                  tracker: ApplicationTracker,
                  settings: JobApplySettings,
                  config: AgentConfig,
                  llm: Any | None = None) -> "JobAgent":
        """Bangun agen langsung dari objek :class:`ApplicationPlan` (dipakai CLI)."""
        agent = cls(tracker=tracker, settings=settings, config=config, llm=llm)
        agent.load_plan(plan)
        return agent

    @classmethod
    def from_packets_file(cls, packets_file: Path, *,
                          tracker: ApplicationTracker,
                          settings: JobApplySettings,
                          config: AgentConfig,
                          llm: Any | None = None) -> "JobAgent":
        """Bangun agen dari ``jobapply_packets.json`` hasil plan run.

        File JSON ini ditulis ulang setiap ``plan`` sukses sehingga bisa
        dipakai notebook Colab/Kaggle sebagai input tanpa memanggil API.
        """
        agent = cls(tracker=tracker, settings=settings, config=config, llm=llm)
        packets_file = Path(packets_file)
        if not packets_file.is_file():
            raise FileNotFoundError(
                f"{packets_file} not found — run `python -m ooccupy_engine.jobapply plan` first.")
        raw = json.loads(packets_file.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("packets", [])
        agent.packets = [dict(item) for item in items if isinstance(item, dict)]
        return agent

    # -- helpers ------------------------------------------------------------
    def _find(self, job_id: str) -> dict[str, Any] | None:
        wanted = str(job_id).strip().casefold()
        for p in self.packets:
            if str(p.get("job_id", "")).casefold() == wanted:
                return p
        return None

    def _tool_list_packets(self) -> ToolResult:
        slim = [{"job_id": p["job_id"], "title": p["title"],
                 "company": p["company"], "score": p["score"],
                 "tracked": p["job_id"] in self.tracker.known_ids()}
                for p in self.packets]
        return ToolResult(True, slim)

    def _tool_get_packet(self, job_id: str) -> ToolResult:
        p = self._find(job_id)
        return ToolResult(bool(p), p or f"unknown job_id {job_id!r}")

    def _tool_score_fit(self, job_id: str) -> ToolResult:
        p = self._find(job_id)
        if not p:
            return ToolResult(False, f"unknown job_id {job_id!r}")
        bonus = 10 if p.get("has_cover_letter") else 0
        url_ok = 5 if (p.get("application_url") or p.get("job_url")) else 0
        fit = min(100, int(p.get("score", 0)) + bonus + url_ok)
        return ToolResult(True, {"fit": fit,
                                 "reason": "planner score + cover/url bonuses"})

    def _tool_mark_applied(self, job_id: str) -> ToolResult:
        p = self._find(job_id)
        if not p:
            return ToolResult(False, f"unknown job_id {job_id!r}")
        if not (p.get("application_url") or p.get("job_url")):
            return ToolResult(False, "packet has no apply/job URL")
        if self.config.dry_run or not self.config.allow_submit:
            self.notes.append(f"dry-run: would apply {job_id}")
            return ToolResult(True, {"recorded": False,
                                     "note": "dry_run/submit-disabled; not marked applied"})
        self.tracker.mark_applied(str(p["job_id"]))
        self.tracker.save()
        return ToolResult(True, {"recorded": True})

    def _tool_mark_skipped(self, job_id: str, reason: str = "") -> ToolResult:
        p = self._find(job_id)
        if not p:
            return ToolResult(False, f"unknown job_id {job_id!r}")
        self.tracker.mark_skipped(str(p["job_id"]))
        self.tracker.save()
        self.notes.append(f"skipped {job_id}: {reason or '(no reason)'}")
        return ToolResult(True, {"recorded": True, "reason": reason})

    def _tool_open_apply_url(self, job_id: str) -> ToolResult:
        p = self._find(job_id)
        if not p:
            return ToolResult(False, f"unknown job_id {job_id!r}")
        url = p.get("application_url") or p.get("job_url") or ""
        if not url.startswith("https://"):
            return ToolResult(False, f"no usable apply URL for {job_id}")
        try:
            resp = httpx.get(url, follow_redirects=True,
                             timeout=min(15.0, self.config.timeout_sec))
            return ToolResult(resp.status_code < 400,
                              {"status": resp.status_code, "final_url": str(resp.url)})
        except httpx.HTTPError as exc:
            return ToolResult(False, f"URL check failed: {exc}")

    async def _tool_persist_status(self, job_id: str, status: str) -> ToolResult:
        p = self._find(job_id)
        if not p:
            return ToolResult(False, f"unknown job_id {job_id!r}")
        db_url = self.settings.database_url
        if not db_url:
            return ToolResult(False, "database_url not configured")
        from .database import Database  # lazy: asyncpg opsional
        try:
            db = await Database.connect(db_url)
            try:
                ok = await db.save_applied_job(
                    job_id=str(p["job_id"]),
                    title=p.get("title") or "(unknown)",
                    company=p.get("company") or "(unknown)",
                    job_url=p.get("job_url") or p.get("application_url") or "",
                    apply_url=p.get("application_url") or None,
                    source="jobapply-agent",
                    status=status if status in {"applied", "interview", "offer",
                                                "rejected", "skipped"} else "applied")
                return ToolResult(bool(ok), {"persisted": bool(ok)})
            finally:
                await db.close()
        except Exception as exc:  # noqa: BLE001 — fail-soft by design
            logger.warning("Agent persist_status failed for %s: %s", job_id, exc)
            return ToolResult(False, f"db error: {exc}")

    # -- parsing -------------------------------------------------------------
    @staticmethod
    def _parse_action(text: str) -> dict[str, Any] | None:
        """Ambil objek JSON pertama dari respons LLM (toleran ```blok``` )."""
        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        blob = fenced.group(1) if fenced else text
        start = blob.find("{")
        while start != -1:
            depth = 0
            for i in range(start, len(blob)):
                if blob[i] == "{":
                    depth += 1
                elif blob[i] == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(blob[start:i + 1])
                            if isinstance(obj, dict) and "tool" in obj:
                                return obj
                        except json.JSONDecodeError:
                            break
            start = blob.find("{", start + 1)
        return None

    # -- main loop -------------------------------------------------------------
    def run(self) -> dict[str, Any]:
        """Jalankan loop ReAct sampai ``finish`` atau ``max_steps`` tercapai."""
        if not self.packets:
            return {"steps": 0, "actions": [], "finished": False,
                    "summary": "no packets loaded", "error": None}

        context = {
            "policy": {"dry_run": self.config.dry_run,
                       "submit_enabled": self.config.submit_enabled},
            "packets": self.packets,
        }
        self._history = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {"role": "user",
             "content": "Here are the prepared packets:\n"
                        + json.dumps(context, ensure_ascii=False)[:6000]},
        ]

        finished = False
        summary  = ""
        error: str | None = None

        for step in range(1, self.config.max_steps + 1):
            try:
                reply = self.llm.chat(self._history)
            except AgentLLMError as exc:
                error = str(exc)
                logger.error("Agent LLM transport failed at step %d: %s", step, exc)
                break
            action = self._parse_action(reply)
            if action is None:
                self._history.append({"role": "user",
                                      "content": "Invalid reply. Respond with ONLY one JSON "
                                                 "object {\"thought\":..., \"tool\":..., \"args\":...}."})
                logger.warning("Agent step %d returned unparseable action.", step)
                continue

            tool = str(action.get("tool", "")).strip()
            args = action.get("args") or {}
            if not isinstance(args, dict):
                args = {}
            record = {"step": step, "thought": str(action.get("thought", ""))[:300],
                      "tool": tool, "args": args}
            result = self._dispatch(tool, args)
            record["ok"] = result.ok
            record["result"] = _truncate(result.value)
            self.actions.append(record)
            logger.info("Agent step %d: tool=%s ok=%s", step, tool, result.ok)

            self._history.append({"role": "assistant", "content": json.dumps(action, ensure_ascii=False)})
            self._history.append({"role": "user",
                                  "content": f"TOOL_RESULT: {json.dumps(_truncate(result.value), ensure_ascii=False)[:2000]}"})

            if tool == "finish":
                finished = True
                summary = str(args.get("summary", ""))
                break

        if not finished and error is None:
            summary = f"stopped after {self.config.max_steps} steps without finish()"

        return {
            "steps"    : len(self.actions),
            "actions"  : self.actions,
            "notes"    : self.notes,
            "applied"  : sorted(self.tracker.applied_ids()),
            "skipped"  : sorted(self.tracker.skipped_ids()),
            "finished" : finished,
            "summary"  : summary,
            "error"    : error,
            "dry_run"  : self.config.dry_run,
        }

    def _dispatch(self, tool: str, args: dict[str, Any]) -> ToolResult:
        handlers: dict[str, Callable[..., ToolResult]] = {
            "list_packets"   : lambda: self._tool_list_packets(),
            "get_packet"     : lambda: self._tool_get_packet(str(args.get("job_id", ""))),
            "score_fit"      : lambda: self._tool_score_fit(str(args.get("job_id", ""))),
            "mark_applied"   : lambda: self._tool_mark_applied(str(args.get("job_id", ""))),
            "mark_skipped"   : lambda: self._tool_mark_skipped(str(args.get("job_id", "")),
                                                               str(args.get("reason", ""))),
            "open_apply_url" : lambda: self._tool_open_apply_url(str(args.get("job_id", ""))),
            "finish"         : lambda: ToolResult(True, {"summary": str(args.get("summary", ""))}),
        }
        handler = handlers.get(tool)
        if handler is None:
            return ToolResult(False, f"unknown tool {tool!r}; choose from {sorted(handlers)}")
        try:
            return handler()
        except Exception as exc:  # noqa: BLE001 — satu tool gagal ≠ seluruh run batal
            return ToolResult(False, f"tool {tool} raised: {exc}")


def _truncate(value: Any, limit: int = 1500) -> Any:
    rendered = json.dumps(value, ensure_ascii=False, default=str)
    if len(rendered) <= limit:
        return value
    return rendered[:limit] + "...[truncated]"


# ---------------------------------------------------------------------------
# Entrypoint untuk CLI (`python -m ooccupy_engine.jobapply agent`)
# ---------------------------------------------------------------------------
def run_agent_cli(argv: Sequence[str] | None = None, *,
                  plan: ApplicationPlan | None = None) -> int:
    """Subcommand ``agent``: jalankan loop ReAct di atas hasil planning.

    Sumber packet, urut prioritas: objek ``plan`` (dipakai ``__main__``),
    lalu ``--packets-file``, lalu ``<output>/jobapply_packets.json`` yang
    ditulis oleh ``plan``.
    """
    import argparse
    parser = argparse.ArgumentParser(prog="jobapply agent",
                                     description="Agentic AI collaborator untuk jobapply.")
    parser.add_argument("--output", type=Path, default=None,
                        help="Folder artifacts jobapply (default dari config).")
    parser.add_argument("--packets-file", type=Path, default=None,
                        help="JSON packet alternatif (default: <output>/jobapply_packets.json).")
    parser.add_argument("--endpoint", default=None, help="URL publik Ollama/tunnel.")
    parser.add_argument("--model", default=None)
    parser.add_argument("--token-env", default="JOBAPPLY_AGENT_TOKEN",
                        help="Nama env var berisi bearer token (token tidak dibaca dari CLI).")
    parser.add_argument("--max-steps", type=int, default=None)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=None,
                        help="Paksa dry-run walau INI/env menyalakan live.")
    parser.add_argument("--live", dest="dry_run", action="store_false",
                        help="Matikan dry-run (tetap butuh JOBAPPLY_AGENT_ALLOW_SUBMIT=true).")
    args = parser.parse_args(list(argv if argv is not None else sys.argv[1:]))

    settings = JobApplySettings.load()
    endpoint = args.endpoint or settings.agent_endpoint
    if not endpoint:
        logger.error("Agent endpoint kosong. Set [jobapply] agent_endpoint di "
                     "configuration.ini atau JOBAPPLY_AGENT_ENDPOINT "
                     "(URL tunnel Colab/Kaggle kamu).")
        print(json.dumps({"error": "agent_endpoint_not_configured",
                          "hint": "jalankan Ollama+ngrok di Colab/Kaggle lalu isi secret JOBAPPLY_AGENT_ENDPOINT"}))
        return 2

    import os
    config = AgentConfig.from_settings(settings, dry_run=args.dry_run)
    config.endpoint = endpoint
    if args.model:
        config.model = args.model
    if args.max_steps:
        config.max_steps = args.max_steps
    token = os.getenv(args.token_env, "").strip() or config.token
    config.token = token

    output_dir = Path(args.output) if args.output else settings.output_dir
    tracker = ApplicationTracker(settings.tracker_file)
    try:
        if plan is not None:
            agent = JobAgent.from_plan(plan, tracker=tracker,
                                       settings=settings, config=config)
        else:
            packets_file = (args.packets_file
                            or (output_dir / "jobapply_packets.json"))
            agent = JobAgent.from_packets_file(Path(packets_file), tracker=tracker,
                                               settings=settings, config=config)
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        print(json.dumps({"error": "packets_not_found", "message": str(exc)}))
        return 2

    logger.info("Starting agent: endpoint=%s model=%s steps<=%s dry_run=%s submit=%s",
                config.endpoint, config.model, config.max_steps,
                config.dry_run, config.submit_enabled)
    started = time.monotonic()
    try:
        summary = agent.run()
    finally:
        agent.llm.close()
    summary["duration_ms"] = int((time.monotonic() - started) * 1000)

    report_path = Path(output_dir) / "agent_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    summary["report"] = str(report_path)
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary.get("error") is None else 1


if __name__ == "__main__":
    raise SystemExit(run_agent_cli())
