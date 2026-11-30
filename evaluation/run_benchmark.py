"""Benchmark experimental independente com telemetria real da API Gemini e calibração de limiar."""

from __future__ import annotations

import csv
import json
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from backend.agentes import (
    DEFAULT_GEMINI_MODEL,
    FiscalPdfInput,
    GeminiLLMClient,
    JuristaInput,
    LLMConfig,
    TradutorInput,
    TranslationStatus,
    generate_audit_report,
    run_fiscal_pdf_agent,
    run_jurista_agent,
    run_tradutor_agent,
)
from backend.agentes.client import GeminiTransport
from backend.leitura import import_invoices_csv, parse_nfe, read_docx, read_pdf
from backend.motor import apply_amendments, audit_invoice
from backend.schemas import (
    Amendment,
    AuditClassification,
    Contract,
    ContractRule,
    Invoice,
    ReviewStatus,
    RuleRelation,
    RuleType,
    ValidityPeriod,
)
from tests.fixtures.synthetic_files import build_synthetic_docx, build_synthetic_pdf

EVAL_DIR = Path(__file__).resolve().parent
CONTRACTS_DIR = EVAL_DIR / "contracts"
RESULTS_DIR = EVAL_DIR / "results"
NOW_TS = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _build_nfe_xml(
    *,
    number: str,
    supplier: str,
    cnpj: str,
    issue_date: str,
    contract_id: str,
    competence: str,
    item_desc: str,
    qty: str,
    unit: str,
    unit_val: str,
    total_val: str,
) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">\n'
        "  <NFe>\n"
        '    <infNFe Id="NFe35261111222333000181550010000001011000001011" versao="4.00">\n'
        f"      <ide><nNF>{number}</nNF><dhEmi>{issue_date}T10:00:00-03:00</dhEmi></ide>\n"
        f"      <emit><CNPJ>{cnpj}</CNPJ><xNome>{supplier}</xNome></emit>\n"
        '      <det nItem="1">\n'
        "        <prod>\n"
        f"          <xProd>{item_desc}</xProd>\n"
        f"          <uCom>{unit}</uCom>\n"
        f"          <qCom>{qty}</qCom>\n"
        f"          <vUnCom>{unit_val}</vUnCom>\n"
        f"          <vProd>{total_val}</vProd>\n"
        "        </prod>\n"
        "      </det>\n"
        f"      <total><ICMSTot><vNF>{total_val}</vNF></ICMSTot></total>\n"
        "      <infAdic>\n"
        f"        <infCpl>Contrato {contract_id}; Competencia {competence}</infCpl>\n"
        "      </infAdic>\n"
        "    </infNFe>\n"
        "  </NFe>\n"
        "</nfeProc>\n"
    )
    return xml.encode("utf-8")


def prepare_independent_dataset() -> dict[str, Any]:
    """Gera a base experimental independente (fora do CT-2026-001) e grava o gabarito congelado."""
    CONTRACTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    files: dict[str, bytes] = {
        "ct_val_001_base.pdf": build_synthetic_pdf(
            [
                [
                    "CONTRATO DE SERVICOS DE INFRAESTRUTURA CLOUD - CT-VAL-001",
                    "Contratante: Empresa Alpha Tecnologia S.A.",
                    "Contratada: CloudOps Servicos Digitais Ltda. (CNPJ: 22.333.444/0001-81)",
                    "Clausula 1 - Objeto: Suporte e operacao de infraestrutura cloud 24x7.",
                    "Clausula 2 - Vigencia: 01/01/2026 a 31/12/2026.",
                    "Clausula 3 - Valor Mensal: O valor mensal fixo dos servicos e "
                    "de R$ 15.000,00.",
                ],
                [
                    "Clausula 4 - Franquia de Horas: Inclui franquia mensal de 50 horas tecnicas.",
                    "Clausula 5 - Hora Excedente: Cada hora excedente sera cobrada a R$ 200,00.",
                    "Clausula 6 - Reajuste: Reajuste anual pelo indice IGP-M.",
                ],
            ]
        ),
        "ct_val_001_aditivo_01.pdf": build_synthetic_pdf(
            [
                [
                    "PRIMEIRO TERMO ADITIVO AO CONTRATO CT-VAL-001",
                    "Contratada: CloudOps Servicos Digitais Ltda.",
                    "Clausula 1 - Alteracao de Preco: A partir de 01/07/2026, o valor mensal fixo",
                    "passa de R$ 15.000,00 para R$ 16.500,00 por ampliacao de escopo.",
                    "Clausula 2 - Ratificacao: Permanecem inalteradas a franquia de 50 horas",
                    "e o valor da hora excedente de R$ 200,00.",
                ]
            ]
        ),
        "ct_val_002_base.docx": build_synthetic_docx(
            [
                (
                    "CONTRATO CT-VAL-002 - LICENCIAMENTO ERP",
                    [
                        "Contratada: SoftCorp Sistemas Ltda. (CNPJ: 33.444.555/0001-81).",
                        "Clausula 1 - Vigencia: De 01/01/2026 a 31/12/2026.",
                        "Clausula 2 - Mensalidade: O licenciamento mensal custa R$ 8.000,00.",
                        "Clausula 3 - Reajuste: Indice oficial IPCA a cada 12 meses.",
                    ],
                )
            ]
        ),
        "ct_val_002_aditivo_01.pdf": build_synthetic_pdf(
            [
                [
                    "PRIMEIRO TERMO ADITIVO AO CONTRATO CT-VAL-002",
                    "Contratada: SoftCorp Sistemas Ltda.",
                    "Clausula 1 - Reducao de Licencas: A partir de 01/08/2026, o valor mensal",
                    "passa de R$ 8.000,00 para R$ 7.500,00.",
                ]
            ]
        ),
        "ct_val_003_base.pdf": build_synthetic_pdf(
            [
                [
                    "CONTRATO DE MANUTENCAO PREDIAL - CT-VAL-003",
                    "Contratada: Predial Engenharia Ltda. (CNPJ: 44.555.666/0001-81)",
                    "Clausula 1 - Vigencia: 01/01/2026 a 31/12/2026.",
                    "Clausula 2 - Preco Mensal: Remuneracao mensal fixa de R$ 12.000,00.",
                ],
                [
                    "Clausula 3 - Franquia: Franquia mensal de 30 horas de atendimento.",
                    "Clausula 4 - Hora Excedente: Hora tecnica excedente fixada em R$ 180,00.",
                ],
            ]
        ),
        "val_nfe_301.xml": _build_nfe_xml(
            number="301",
            supplier="CloudOps Servicos Digitais Ltda.",
            cnpj="22333444000181",
            issue_date="2026-05-30",
            contract_id="CT-VAL-001",
            competence="2026-05",
            item_desc="Mensalidade infraestrutura cloud",
            qty="1",
            unit="mes",
            unit_val="15000.00",
            total_val="15000.00",
        ),
        "val_nfe_302.xml": _build_nfe_xml(
            number="302",
            supplier="CloudOps Servicos Digitais Ltda.",
            cnpj="22333444000181",
            issue_date="2026-09-30",
            contract_id="CT-VAL-001",
            competence="2026-09",
            item_desc="Mensalidade infraestrutura cloud",
            qty="1",
            unit="mes",
            unit_val="15000.00",
            total_val="15000.00",
        ),
        "val_nfe_303.xml": _build_nfe_xml(
            number="303",
            supplier="SoftCorp Sistemas Ltda.",
            cnpj="33444555000181",
            issue_date="2026-10-30",
            contract_id="CT-VAL-002",
            competence="2026-10",
            item_desc="Licenciamento mensal ERP",
            qty="1",
            unit="mes",
            unit_val="8000.00",
            total_val="8000.00",
        ),
        "val_fatura_307.pdf": build_synthetic_pdf(
            [
                [
                    "FATURA DE SERVICOS N. 307",
                    "Emitente: SoftCorp Sistemas Ltda. - CNPJ 33.444.555/0001-81",
                    "Data de Emissao: 30/11/2026 | Competencia: 2026-11",
                    "Referencia: Contrato CT-VAL-002",
                    "Item 1: Licenciamento mensal de software ERP - Qtd: 1 mes - "
                    "Unit: R$ 7.500,00 - Total: R$ 7.500,00",
                    "Valor Total da Fatura: R$ 7.500,00",
                ]
            ]
        ),
        "val_fatura_308.pdf": build_synthetic_pdf(
            [
                [
                    "FATURA DE SERVICOS N. 308",
                    "Emitente: Predial Engenharia Ltda. - CNPJ 44.555.666/0001-81",
                    "Data de Emissao: 31/08/2026 | Competencia: 2026-08",
                    "Referencia: Contrato CT-VAL-003",
                    "Item 1: Taxa extraordinaria de disponibilidade operacional - "
                    "Qtd: 1 un - Unit: R$ 12.000,00 - Total: R$ 12.000,00",
                    "Valor Total da Fatura: R$ 12.000,00",
                ]
            ]
        ),
    }

    csv_rows = [
        (
            "numero",
            "fornecedor",
            "cnpj",
            "contrato",
            "emissao",
            "competencia",
            "total_nota",
            "horas_medidas",
            "descricao",
            "quantidade",
            "unidade",
            "valor_unitario",
            "valor_total",
        ),
        (
            "304",
            "CloudOps Servicos Digitais Ltda.",
            "22.333.444/0001-81",
            "CT-VAL-001",
            "2026-06-30",
            "2026-06",
            "16.600,00",
            "56",
            "Mensalidade infraestrutura cloud",
            "1",
            "mes",
            "15.000,00",
            "15.000,00",
        ),
        (
            "304",
            "CloudOps Servicos Digitais Ltda.",
            "22.333.444/0001-81",
            "CT-VAL-001",
            "2026-06-30",
            "2026-06",
            "16.600,00",
            "56",
            "Horas excedentes cloud",
            "8",
            "hora",
            "200,00",
            "1.600,00",
        ),
        (
            "305",
            "Predial Engenharia Ltda.",
            "44.555.666/0001-81",
            "CT-VAL-003",
            "2026-04-30",
            "2026-04",
            "12.000,00",
            "30",
            "Mensalidade manutencao predial",
            "1",
            "mes",
            "12.000,00",
            "12.000,00",
        ),
        (
            "306",
            "Predial Engenharia Ltda.",
            "44.555.666/0001-81",
            "CT-VAL-003",
            "2027-02-28",
            "2027-02",
            "12.000,00",
            "",
            "Mensalidade manutencao predial",
            "1",
            "mes",
            "12.000,00",
            "12.000,00",
        ),
    ]
    csv_text = "\n".join(";".join(row) for row in csv_rows) + "\n"
    files["val_csv_lote.csv"] = csv_text.encode("utf-8")

    for name, content in files.items():
        (CONTRACTS_DIR / name).write_bytes(content)

    ground_truth = {
        "dataset": "Base Experimental Independente (CT-VAL-001, CT-VAL-002, CT-VAL-003)",
        "inventory": {
            "base_contracts_pdf": 2,
            "base_contracts_docx": 1,
            "amendments_pdf": 2,
            "invoices_xml": 3,
            "invoices_csv": 3,
            "invoices_pdf": 2,
            "total_documents": 13,
        },
        "contracts_expected_rules": {
            "ct_val_001_base.pdf": [
                {"rule_type": "MONTHLY_PRICE", "value": "15000.00"},
                {"rule_type": "FRANCHISE", "quantity": "50"},
                {"rule_type": "OVERAGE_PRICE", "value": "200.00"},
                {"rule_type": "ADJUSTMENT", "index": "IGP-M"},
            ],
            "ct_val_001_aditivo_01.pdf": [
                {"rule_type": "MONTHLY_PRICE", "value": "16500.00", "start": "2026-07-01"},
            ],
            "ct_val_002_base.docx": [
                {"rule_type": "MONTHLY_PRICE", "value": "8000.00"},
                {"rule_type": "ADJUSTMENT", "index": "IPCA"},
            ],
            "ct_val_002_aditivo_01.pdf": [
                {"rule_type": "MONTHLY_PRICE", "value": "7500.00", "start": "2026-08-01"},
            ],
            "ct_val_003_base.pdf": [
                {"rule_type": "MONTHLY_PRICE", "value": "12000.00"},
                {"rule_type": "FRANCHISE", "quantity": "30"},
                {"rule_type": "OVERAGE_PRICE", "value": "180.00"},
            ],
        },
        "invoices_pdf_expected": {
            "val_fatura_307.pdf": {
                "number": "307",
                "competence": "2026-11",
                "total": "7500.00",
                "contract_ref": "CT-VAL-002",
            },
            "val_fatura_308.pdf": {
                "number": "308",
                "competence": "2026-08",
                "total": "12000.00",
                "contract_ref": "CT-VAL-003",
            },
        },
        "invoices_expected_classification": {
            "301": "NO_DIVERGENCE",
            "302": "DIVERGENCE",
            "303": "DIVERGENCE",
            "304": "DIVERGENCE",
            "305": "NO_DIVERGENCE",
            "306": "NEEDS_REVIEW",
            "307": "NO_DIVERGENCE",
            "308": "NEEDS_REVIEW",
        },
    }
    (CONTRACTS_DIR / "ground_truth.json").write_text(
        json.dumps(ground_truth, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return ground_truth


class TelemetryRecorder:
    """Captura latência, tokens reais (usage_metadata) e retentativas por chamada ao Gemini."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.calls: list[dict[str, Any]] = []
        self.current_stage = "unknown"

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
                dt = time.perf_counter() - t0
                self.calls.append(
                    {
                        "stage": self.current_stage,
                        "model": model,
                        "latency_s": round(dt, 3),
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "status": f"ERROR:{type(exc).__name__}",
                    }
                )
                raise LLMExecutionError(f"falha na chamada ao modelo {model}: {exc}") from exc

            dt = time.perf_counter() - t0
            usage = getattr(response, "usage_metadata", None)
            in_tok = getattr(usage, "prompt_token_count", 0) or 0
            out_tok = getattr(usage, "candidates_token_count", 0) or 0
            self.calls.append(
                {
                    "stage": self.current_stage,
                    "model": getattr(response, "model_version", None) or model,
                    "latency_s": round(dt, 3),
                    "input_tokens": int(in_tok),
                    "output_tokens": int(out_tok),
                    "status": "OK",
                }
            )
            text = getattr(response, "text", None)
            if not isinstance(text, str) or not text.strip():
                raise LLMExecutionError(f"resposta vazia do modelo {model}")
            return text

        return _transport


def run_benchmark() -> None:
    gt = prepare_independent_dataset()
    config = LLMConfig.from_env()
    if config.model in ("gemini-2.5-flash", "gemini-2.5-flash-lite"):
        config = config.model_copy(update={"model": DEFAULT_GEMINI_MODEL})

    recorder = TelemetryRecorder(config)
    client = GeminiLLMClient(config, transport=recorder.make_transport())

    contracts = {
        "CT-VAL-001": Contract.model_validate(
            {
                "id": "CT-VAL-001",
                "company": "Empresa Alpha Tecnologia S.A.",
                "supplier": "CloudOps Servicos Digitais Ltda.",
                "supplier_cnpj": "22.333.444/0001-81",
                "subject": "Infraestrutura Cloud",
                "validity": {"start": "2026-01-01", "end": "2026-12-31"},
                "comparison_tolerance": "0.00",
                "status": "ACTIVE",
            }
        ),
        "CT-VAL-002": Contract.model_validate(
            {
                "id": "CT-VAL-002",
                "company": "Empresa Alpha Tecnologia S.A.",
                "supplier": "SoftCorp Sistemas Ltda.",
                "supplier_cnpj": "33.444.555/0001-81",
                "subject": "Licenciamento ERP",
                "validity": {"start": "2026-01-01", "end": "2026-12-31"},
                "comparison_tolerance": "0.00",
                "status": "ACTIVE",
            }
        ),
        "CT-VAL-003": Contract.model_validate(
            {
                "id": "CT-VAL-003",
                "company": "Empresa Alpha Tecnologia S.A.",
                "supplier": "Predial Engenharia Ltda.",
                "supplier_cnpj": "44.555.666/0001-81",
                "subject": "Manutencao Predial",
                "validity": {"start": "2026-01-01", "end": "2026-12-31"},
                "comparison_tolerance": "0.00",
                "status": "ACTIVE",
            }
        ),
    }

    # --- FLUXO A: Contratos e Aditivos ---
    flow_a_docs = [
        ("ct_val_001_base.pdf", "CT-VAL-001", "pdf", False),
        ("ct_val_001_aditivo_01.pdf", "CT-VAL-001", "pdf", True),
        ("ct_val_002_base.docx", "CT-VAL-002", "docx", False),
        ("ct_val_002_aditivo_01.pdf", "CT-VAL-002", "pdf", True),
        ("ct_val_003_base.pdf", "CT-VAL-003", "pdf", False),
    ]

    extracted_rules_by_contract: dict[str, list[ContractRule]] = {k: [] for k in contracts}
    amendments_by_contract: dict[str, list[Amendment]] = {k: [] for k in contracts}
    flow_a_latencies: list[float] = []
    jurista_total_fields = 0
    jurista_correct_fields = 0
    jurista_retries = 0

    for fname, cid, fmt, is_amend in flow_a_docs:
        t0 = time.perf_counter()
        recorder.current_stage = "jurista"
        path = CONTRACTS_DIR / fname
        if fmt == "pdf":
            parsed = read_pdf(path)
            j_in = JuristaInput.from_pdf(f"doc-{fname}", cid, parsed, is_amendment=is_amend)
        else:
            parsed = read_docx(path)
            j_in = JuristaInput.from_docx(f"doc-{fname}", cid, parsed, is_amendment=is_amend)

        res = run_jurista_agent(j_in, client)
        flow_a_latencies.append(round(time.perf_counter() - t0, 3))
        jurista_retries += max(0, res.attempts - 1)

        # Avaliar campos esperados no gabarito
        expected_list = gt["contracts_expected_rules"][fname]
        for exp in expected_list:
            rtype = RuleType(exp["rule_type"])
            matched = [r for r in res.rules if r.rule_type is rtype]
            if rtype in (RuleType.MONTHLY_PRICE, RuleType.OVERAGE_PRICE):
                jurista_total_fields += 1
                if any(r.value == Decimal(exp["value"]) for r in matched):
                    jurista_correct_fields += 1
                if "start" in exp:
                    jurista_total_fields += 1
                    if any(str(r.validity.start) == exp["start"] for r in matched):
                        jurista_correct_fields += 1
            elif rtype is RuleType.FRANCHISE:
                jurista_total_fields += 1
                if any(r.quantity == Decimal(exp["quantity"]) for r in matched):
                    jurista_correct_fields += 1
            elif rtype is RuleType.ADJUSTMENT:
                jurista_total_fields += 1
                if any(
                    r.adjustment_index and exp["index"] in r.adjustment_index.upper()
                    for r in matched
                ):
                    jurista_correct_fields += 1

        # Simular revisão humana aprovando regras extraídas para alimentar o Fluxo B
        confirmed = [
            r.model_copy(
                update={
                    "review_status": ReviewStatus.CONFIRMED,
                    "validity": ValidityPeriod(
                        start=r.validity.start
                        or (
                            date(2026, 7, 1)
                            if fname == "ct_val_001_aditivo_01.pdf"
                            else date(2026, 8, 1)
                            if fname == "ct_val_002_aditivo_01.pdf"
                            else date(2026, 1, 1)
                        ),
                        end=r.validity.end or (None if is_amend else date(2026, 12, 31)),
                    ),
                }
            )
            for r in res.rules
            if r.review_status is not ReviewStatus.INCONCLUSIVE
        ]
        if not is_amend:
            extracted_rules_by_contract[cid].extend(confirmed)
        else:
            base_monthly = next(
                r for r in extracted_rules_by_contract[cid] if r.rule_type is RuleType.MONTHLY_PRICE
            )
            new_monthly = next(r for r in confirmed if r.rule_type is RuleType.MONTHLY_PRICE)
            eff = date(2026, 7, 1) if cid == "CT-VAL-001" else date(2026, 8, 1)
            amendments_by_contract[cid].append(
                Amendment(
                    id=f"amd-{cid}",
                    affected_rule_id=base_monthly.id,
                    new_rule=new_monthly.model_copy(
                        update={
                            "validity": ValidityPeriod(start=eff, end=None),
                            "relation": RuleRelation.ALTERED,
                            "version": 2,
                        }
                    ),
                    source_document_id=f"doc-{fname}",
                    effective_date=eff,
                    relation=RuleRelation.ALTERED,
                )
            )

    consolidated_rules: dict[str, tuple[ContractRule, ...]] = {}
    for cid, rules in extracted_rules_by_contract.items():
        amds = tuple(amendments_by_contract[cid])
        consolidated_rules[cid] = (
            apply_amendments(tuple(rules), amds).rules if amds else tuple(rules)
        )

    # --- FLUXO B: Cobranças (XML, CSV, PDF) ---
    invoices: list[tuple[Invoice, str]] = []  # (invoice, format)
    for xml_name in ("val_nfe_301.xml", "val_nfe_302.xml", "val_nfe_303.xml"):
        inv = parse_nfe(CONTRACTS_DIR / xml_name, invoice_id=f"inv-{xml_name}")
        invoices.append((inv, "xml"))

    csv_batch = import_invoices_csv(CONTRACTS_DIR / "val_csv_lote.csv")
    for inv in csv_batch:
        invoices.append((inv, "csv"))

    fiscal_total_fields = 0
    fiscal_correct_fields = 0
    fiscal_retries = 0
    pdf_extract_times: dict[str, float] = {}

    for pdf_name in ("val_fatura_307.pdf", "val_fatura_308.pdf"):
        t0 = time.perf_counter()
        recorder.current_stage = "fiscal"
        pdf_res = read_pdf(CONTRACTS_DIR / pdf_name)
        f_res = run_fiscal_pdf_agent(
            FiscalPdfInput.from_pdf(f"doc-{pdf_name}", pdf_res),
            client,
        )
        pdf_extract_times[pdf_name] = time.perf_counter() - t0
        fiscal_retries += max(0, f_res.attempts - 1)
        assert f_res.invoice is not None
        exp = gt["invoices_pdf_expected"][pdf_name]
        fiscal_total_fields += 4
        if f_res.invoice.number == exp["number"]:
            fiscal_correct_fields += 1
        if str(f_res.invoice.reference_period) == exp["competence"]:
            fiscal_correct_fields += 1
        if f_res.invoice.total == Decimal(exp["total"]):
            fiscal_correct_fields += 1
        if f_res.invoice.contract_id == exp["contract_ref"]:
            fiscal_correct_fields += 1
        invoices.append((f_res.invoice, "pdf"))

    # --- Calibração nos limiares 0.75, 0.85, 0.90 ---
    calibration_rows: list[dict[str, Any]] = []
    tradutor_retries = 0
    flow_b_xml_csv_latencies: list[float] = []
    flow_b_pdf_latencies: list[float] = []
    silent_errors_at_85: list[str] = []

    for threshold_str in ("0.75", "0.85", "0.90"):
        threshold = Decimal(threshold_str)
        correct = 0
        fp = 0
        fn = 0
        needs_review_count = 0
        silent_err = 0

        for inv, fmt in invoices:
            t0 = time.perf_counter()
            cid = inv.contract_id or "CT-VAL-001"
            contract = contracts[cid]
            rules = consolidated_rules[cid]
            amds = tuple(amendments_by_contract[cid])

            recorder.current_stage = "tradutor"
            t_res = run_tradutor_agent(
                TradutorInput(
                    document_id=f"doc-inv-{inv.number}",
                    items=inv.items,
                    active_rules=rules,
                ),
                client,
                similarity_threshold=threshold,
            )
            tradutor_retries += max(0, t_res.attempts - 1)

            if t_res.status is TranslationStatus.NEEDS_REVIEW or not t_res.ready_for_calculation:
                predicted = AuditClassification.NEEDS_REVIEW
            else:
                audit_res = audit_invoice(
                    inv,
                    contract=contract,
                    rules=rules,
                    amendments=amds,
                )
                predicted = audit_res.classification
                if threshold_str == "0.85":
                    recorder.current_stage = "relatorio"
                    generate_audit_report(audit_res, client=client)

            dt = time.perf_counter() - t0
            if threshold_str == "0.85":
                if fmt in ("xml", "csv"):
                    flow_b_xml_csv_latencies.append(round(dt, 3))
                else:
                    extra_t = pdf_extract_times.get(f"val_fatura_{inv.number}.pdf", 0.0)
                    flow_b_pdf_latencies.append(round(dt + extra_t, 3))

            expected = AuditClassification(gt["invoices_expected_classification"][inv.number])
            if predicted is AuditClassification.NEEDS_REVIEW:
                needs_review_count += 1
            if predicted is expected:
                correct += 1
            else:
                if (
                    expected is AuditClassification.NO_DIVERGENCE
                    and predicted is AuditClassification.DIVERGENCE
                ):
                    fp += 1
                elif (
                    expected is AuditClassification.DIVERGENCE
                    and predicted is AuditClassification.NO_DIVERGENCE
                ):
                    fn += 1
                    silent_err += 1
                    if threshold_str == "0.85":
                        silent_errors_at_85.append(
                            f"Fatura {inv.number}: esperado {expected.value}, "
                            f"obteve {predicted.value}"
                        )
                elif predicted is not AuditClassification.NEEDS_REVIEW:
                    silent_err += 1
                    if threshold_str == "0.85":
                        silent_errors_at_85.append(
                            f"Fatura {inv.number}: esperado {expected.value}, "
                            f"obteve {predicted.value}"
                        )

        calibration_rows.append(
            {
                "threshold": threshold_str,
                "total_invoices": len(invoices),
                "correct": correct,
                "accuracy_pct": round(100.0 * correct / len(invoices), 2),
                "false_positives": fp,
                "false_negatives": fn,
                "needs_review_referrals": needs_review_count,
                "silent_errors": silent_err,
            }
        )

    # Salvar CSVs e resumo
    with (RESULTS_DIR / "telemetry_calls.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["stage", "model", "latency_s", "input_tokens", "output_tokens", "status"]
        )
        writer.writeheader()
        writer.writerows(recorder.calls)

    with (RESULTS_DIR / "threshold_calibration.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "threshold",
                "total_invoices",
                "correct",
                "accuracy_pct",
                "false_positives",
                "false_negatives",
                "needs_review_referrals",
                "silent_errors",
            ],
        )
        writer.writeheader()
        writer.writerows(calibration_rows)

    by_stage: dict[str, list[dict[str, Any]]] = {}
    for c in recorder.calls:
        if c["status"] == "OK":
            by_stage.setdefault(c["stage"], []).append(c)

    stage_stats = {}
    for st, items in by_stage.items():
        n = len(items)
        stage_stats[st] = {
            "calls": n,
            "avg_latency_s": round(sum(i["latency_s"] for i in items) / n, 3),
            "avg_input_tokens": round(sum(i["input_tokens"] for i in items) / n, 1),
            "avg_output_tokens": round(sum(i["output_tokens"] for i in items) / n, 1),
            "total_input_tokens": sum(i["input_tokens"] for i in items),
            "total_output_tokens": sum(i["output_tokens"] for i in items),
        }

    ok_calls = [c for c in recorder.calls if c["status"] == "OK"]
    err_calls = [c for c in recorder.calls if c["status"] != "OK"]

    summary = {
        "executed_at": NOW_TS.isoformat(),
        "configured_model": config.model,
        "inventory": gt["inventory"],
        "extraction_accuracy": {
            "jurista": {
                "correct": jurista_correct_fields,
                "total": jurista_total_fields,
                "pct": round(100.0 * jurista_correct_fields / jurista_total_fields, 2),
                "retries": jurista_retries,
            },
            "fiscal_pdf": {
                "correct": fiscal_correct_fields,
                "total": fiscal_total_fields,
                "pct": round(100.0 * fiscal_correct_fields / fiscal_total_fields, 2),
                "retries": fiscal_retries,
            },
            "combined": {
                "correct": jurista_correct_fields + fiscal_correct_fields,
                "total": jurista_total_fields + fiscal_total_fields,
                "pct": round(
                    100.0
                    * (jurista_correct_fields + fiscal_correct_fields)
                    / (jurista_total_fields + fiscal_total_fields),
                    2,
                ),
            },
        },
        "tradutor_retries": tradutor_retries,
        "flow_latency_avg_s": {
            "flow_a_contract_or_amendment": round(sum(flow_a_latencies) / len(flow_a_latencies), 3),
            "flow_b_xml_csv": round(
                sum(flow_b_xml_csv_latencies) / len(flow_b_xml_csv_latencies), 3
            ),
            "flow_b_pdf": round(sum(flow_b_pdf_latencies) / len(flow_b_pdf_latencies), 3),
        },
        "calibration": calibration_rows,
        "silent_errors_at_85_details": silent_errors_at_85,
        "telemetry_by_stage": stage_stats,
        "total_calls_ok": len(ok_calls),
        "total_calls_fallback_errors": len(err_calls),
        "models_used_ok": sorted({c["model"] for c in ok_calls}),
        "total_input_tokens": sum(c["input_tokens"] for c in ok_calls),
        "total_output_tokens": sum(c["output_tokens"] for c in ok_calls),
    }
    (RESULTS_DIR / "benchmark_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run_benchmark()
