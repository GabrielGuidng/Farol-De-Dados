"""Avaliação de 60 frases de aditivo (20 dev + 40 validação): Baseline Regex vs Agente Jurista."""

from __future__ import annotations

import csv
import json
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from backend.agentes import (
    DEFAULT_GEMINI_MODEL,
    GeminiLLMClient,
    JuristaInput,
    LLMConfig,
    run_jurista_agent,
)
from backend.agentes.client import GeminiTransport
from backend.leitura import PdfPage, PdfReadResult
from backend.schemas import ReadQuality, ReviewStatus, RuleType

EVAL_DIR = Path(__file__).resolve().parent
PHRASES_DIR = EVAL_DIR / "phrases"
RESULTS_DIR = EVAL_DIR / "results"


def build_annotated_phrases() -> list[dict[str, Any]]:
    """Carrega as 60 frases anotadas (20 desenvolvimento, 40 validação) do JSON congelado."""
    path = PHRASES_DIR / "annotated_phrases.json"
    return json.loads(path.read_text(encoding="utf-8"))


_MONEY_RE = re.compile(r"R\$\s*([0-9]{1,3}(?:\.[0-9]{3})*,[0-9]{2}|[0-9]+,[0-9]{2})")
_HOURS_RE = re.compile(r"\b([0-9]+)\s*(?:horas?|h)\b", re.IGNORECASE)
_DATE_RE = re.compile(r"\b([0-9]{2})/([0-9]{2})/([0-9]{4})\b")
_INDEX_RE = re.compile(r"\b(IPCA|IGP-M|INPC|IPC-FIPE)\b", re.IGNORECASE)


def _parse_br_money(raw: str) -> str:
    return str(Decimal(raw.replace(".", "").replace(",", ".")))


def _parse_br_date(day: str, month: str, year: str) -> str:
    return f"{year}-{month}-{day}"


def extract_with_regex_baseline(text: str) -> tuple[str, str, str | None]:
    """
    Extrator baseline ingênuo por regex:
    - Pega a primeira ocorrência de valor monetário/horas/índice/data.
    - Serve exatamente para medir o ganho do Agente Jurista + ancoragem sobre regex simples.
    """
    lower = text.lower()
    dates = [_parse_br_date(d, m, y) for d, m, y in _DATE_RE.findall(text)]
    first_date = dates[0] if dates else None

    if "prorrog" in lower or "estendid" in lower or "renovad" in lower or "vigorar até" in lower:
        return ("EXTENSION", first_date or "", None)
    if "excedente" in lower or "adicional" in lower:
        m = _MONEY_RE.search(text)
        return ("OVERAGE_PRICE", _parse_br_money(m.group(1)) if m else "", first_date)
    if "franquia" in lower:
        h = _HOURS_RE.search(text)
        return ("FRANCHISE", h.group(1) if h else "", first_date)
    if "índice" in lower or "indice" in lower or _INDEX_RE.search(text):
        idx = _INDEX_RE.search(text)
        return ("ADJUSTMENT", idx.group(1).upper() if idx else "", first_date)
    m = _MONEY_RE.search(text)
    if m:
        return ("MONTHLY_PRICE", _parse_br_money(m.group(1)), first_date)
    return ("NONE", "", None)


class PhraseTelemetry:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def make_transport(self) -> GeminiTransport:
        from google import genai
        from google.genai import errors as genai_errors
        from google.genai import types

        from backend.agentes.client import LLMExecutionError
        from backend.agentes.gemini_provider import build_gemini_json_schema

        def _transport(
            api_key: str,
            model: str,
            system_prompt: str,
            user_prompt: str,
            response_schema: type[Any],
        ) -> str:
            t0 = time.perf_counter()
            json_schema = build_gemini_json_schema(response_schema)
            try:
                client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(
                        timeout=45_000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
                response = client.models.generate_content(
                    model=model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_json_schema=json_schema,
                        temperature=0.0,
                    ),
                )
            except (genai_errors.APIError, OSError) as exc:
                self.calls.append(
                    {
                        "model": model,
                        "latency_s": round(time.perf_counter() - t0, 3),
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "status": f"ERROR:{type(exc).__name__}",
                    }
                )
                raise LLMExecutionError(f"falha na chamada ao modelo {model}: {exc}") from exc

            usage = getattr(response, "usage_metadata", None)
            self.calls.append(
                {
                    "model": getattr(response, "model_version", None) or model,
                    "latency_s": round(time.perf_counter() - t0, 3),
                    "input_tokens": int(getattr(usage, "prompt_token_count", 0) or 0),
                    "output_tokens": int(getattr(usage, "candidates_token_count", 0) or 0),
                    "status": "OK",
                }
            )
            text = getattr(response, "text", None)
            if not isinstance(text, str) or not text.strip():
                raise LLMExecutionError(f"resposta vazia do modelo {model}")
            return text

        return _transport


def _match_jurista(item: dict[str, Any], rules: tuple[Any, ...]) -> tuple[str, str]:
    """Classifica resultado do Jurista em: EXACT, SIGNALED, OMISSION, SILENT_ERROR."""
    exp_type = item["expected_rule_type"]
    exp_val = item["expected_value"]
    exp_start = item["expected_start_date"]

    if exp_type == "NONE":
        if not rules:
            return ("EXACT", "Nenhuma regra extraída conforme esperado.")
        if all(r.review_status is ReviewStatus.INCONCLUSIVE for r in rules):
            return ("SIGNALED", "Regra marcada como INCONCLUSIVE.")
        return ("SILENT_ERROR", f"Extraiu regra indevida: {rules[0].rule_type.value}")

    if not rules:
        return ("OMISSION", "Nenhuma regra extraída.")

    # Procura regra do tipo esperado
    rtype = RuleType(exp_type)
    same_type = [r for r in rules if r.rule_type is rtype]
    if not same_type:
        if all(r.review_status is ReviewStatus.INCONCLUSIVE for r in rules):
            return ("SIGNALED", "Tipo divergente marcado como INCONCLUSIVE.")
        return ("SILENT_ERROR", f"Tipo incorreto: {[r.rule_type.value for r in rules]}")

    r = same_type[0]
    val_ok = False
    if rtype in (RuleType.MONTHLY_PRICE, RuleType.OVERAGE_PRICE):
        val_ok = r.value == Decimal(exp_val)
    elif rtype is RuleType.FRANCHISE:
        val_ok = r.quantity == Decimal(exp_val)
    elif rtype is RuleType.EXTENSION:
        val_ok = str(r.validity.end) == exp_val
    elif rtype is RuleType.ADJUSTMENT:
        val_ok = bool(r.adjustment_index and exp_val in r.adjustment_index.upper())

    start_ok = True
    if exp_start is not None and r.validity.start is not None:
        start_ok = str(r.validity.start) == exp_start

    if val_ok and start_ok:
        return ("EXACT", "Extração exata e ancorada.")
    if r.review_status is ReviewStatus.INCONCLUSIVE:
        return ("SIGNALED", "Divergência bloqueada como INCONCLUSIVE pelo verificador.")
    return (
        "SILENT_ERROR",
        f"Valor/data divergente sem INCONCLUSIVE: "
        f"val={r.value or r.quantity}, start={r.validity.start}",
    )


def run_evaluation() -> None:
    PHRASES_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    phrases = build_annotated_phrases()
    (PHRASES_DIR / "annotated_phrases.json").write_text(
        json.dumps(phrases, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    config = LLMConfig.from_env()
    if config.model in ("gemini-2.5-flash", "gemini-2.5-flash-lite"):
        config = config.model_copy(update={"model": DEFAULT_GEMINI_MODEL})
    telemetry = PhraseTelemetry()
    client = GeminiLLMClient(config, transport=telemetry.make_transport())

    rows_out: list[dict[str, Any]] = []
    # Rodar regex nos 60 e Jurista nos 40 de validação (ou todos os 60!)
    # Rodando nos 60 para ter métricas completas de dev (20) e validação (40).
    for idx, item in enumerate(phrases, start=1):
        rx_type, rx_val, rx_start = extract_with_regex_baseline(item["text"])
        rx_exact = (
            rx_type == item["expected_rule_type"]
            and rx_val == item["expected_value"]
            and (item["expected_start_date"] is None or rx_start == item["expected_start_date"])
        )

        pdf_stub = PdfReadResult(
            pages=(PdfPage(page_number=1, text=item["text"]),),
            full_text=item["text"],
            read_quality=ReadQuality.OK,
        )
        j_in = JuristaInput.from_pdf(
            f"doc-{item['id']}",
            "CT-PHRASES",
            pdf_stub,
            is_amendment=True,
        )
        res = run_jurista_agent(j_in, client)
        outcome, detail = _match_jurista(item, res.rules)
        rows_out.append(
            {
                "id": item["id"],
                "split": item["split"],
                "expected_type": item["expected_rule_type"],
                "expected_value": item["expected_value"],
                "regex_type": rx_type,
                "regex_value": rx_val,
                "regex_exact": rx_exact,
                "jurista_outcome": outcome,
                "jurista_detail": detail,
            }
        )
        if idx % 10 == 0:
            print(f"Processed {idx}/{len(phrases)} phrases", flush=True)

    with (RESULTS_DIR / "phrases_comparison.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        writer.writeheader()
        writer.writerows(rows_out)

    def _summarize(subset: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(subset)
        rx_ok = sum(1 for r in subset if r["regex_exact"])
        j_exact = sum(1 for r in subset if r["jurista_outcome"] == "EXACT")
        j_sig = sum(1 for r in subset if r["jurista_outcome"] == "SIGNALED")
        j_om = sum(1 for r in subset if r["jurista_outcome"] == "OMISSION")
        j_sil = sum(1 for r in subset if r["jurista_outcome"] == "SILENT_ERROR")
        return {
            "n": n,
            "regex_exact": rx_ok,
            "regex_accuracy_pct": round(100.0 * rx_ok / n, 2),
            "jurista_exact": j_exact,
            "jurista_accuracy_pct": round(100.0 * j_exact / n, 2),
            "jurista_signaled_inconclusive": j_sig,
            "jurista_omissions": j_om,
            "jurista_silent_errors": j_sil,
        }

    ok_calls = [c for c in telemetry.calls if c["status"] == "OK"]
    summary = {
        "total_phrases": len(phrases),
        "dev": _summarize([r for r in rows_out if r["split"] == "dev"]),
        "val": _summarize([r for r in rows_out if r["split"] == "val"]),
        "all": _summarize(rows_out),
        "telemetry": {
            "calls_ok": len(ok_calls),
            "fallback_errors": len(telemetry.calls) - len(ok_calls),
            "avg_latency_s": round(sum(c["latency_s"] for c in ok_calls) / len(ok_calls), 3),
            "total_input_tokens": sum(c["input_tokens"] for c in ok_calls),
            "total_output_tokens": sum(c["output_tokens"] for c in ok_calls),
        },
    }
    (RESULTS_DIR / "phrases_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run_evaluation()
