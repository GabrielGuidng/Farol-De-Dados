"""Gera o kit enxuto e completo de apresentação ao vivo em `docs/apresentacao_ao_vivo/`."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.schemas.cnpj import is_valid_cnpj  # noqa: E402
from tests.fixtures.synthetic_files import build_synthetic_docx, build_synthetic_pdf  # noqa: E402

OUTPUT_DIR = ROOT_DIR / "docs" / "apresentacao_ao_vivo"

CONTRACT_ID = "CT-2026-010"
BUYER_NAME = "Empresa Exemplo Logística S.A."
BUYER_CNPJ = "11.222.333/0001-81"
SUPPLIER_NAME = "Tech Serviços Continuados Ltda."
SUPPLIER_CNPJ = "34.028.316/0001-03"


def _build_invoices_csv() -> str:
    header = (
        "numero;fornecedor;cnpj;contrato;emissao;competencia;total_nota;"
        "inss_retido;iss_retido;valor_liquido;descricao;quantidade;unidade;"
        "valor_unitario;valor_total"
    )
    # (numero, emissao, competencia, bruto, inss, iss, liquido)
    rows_spec = [
        ("101", "2026-01-30", "2026-01", "20.000,00", "2.200,00", "600,00", "17.200,00"),
        ("102", "2026-02-27", "2026-02", "20.000,00", "2.200,00", "600,00", "17.200,00"),
        ("103", "2026-03-30", "2026-03", "20.000,00", "2.200,00", "600,00", "17.200,00"),
        ("104", "2026-04-29", "2026-04", "20.000,00", "2.200,00", "600,00", "17.200,00"),
        ("105", "2026-05-29", "2026-05", "24.000,00", "2.640,00", "720,00", "20.640,00"),
        ("106", "2026-06-30", "2026-06", "24.000,00", "2.640,00", "720,00", "20.640,00"),
        # Competência 2026-07 com duplicidade intencional (107 e 107-B)
        ("107", "2026-07-30", "2026-07", "24.000,00", "2.640,00", "720,00", "20.640,00"),
        ("107-B", "2026-07-31", "2026-07", "24.000,00", "2.640,00", "720,00", "20.640,00"),
        ("108", "2026-08-31", "2026-08", "24.000,00", "2.640,00", "720,00", "20.640,00"),
        ("109", "2026-09-30", "2026-09", "22.000,00", "2.420,00", "660,00", "18.920,00"),
        # Competência 2026-10 com sobrepreço: cobrou R$ 24.000,00 após redução para R$ 22.000,00
        ("110", "2026-10-30", "2026-10", "24.000,00", "2.640,00", "720,00", "20.640,00"),
    ]
    lines = [header]
    for num, emissao, comp, bruto, inss, iss, liquido in rows_spec:
        lines.append(
            f"{num};{SUPPLIER_NAME};{SUPPLIER_CNPJ};{CONTRACT_ID};{emissao};{comp};"
            f"{bruto};{inss};{iss};{liquido};Suporte de TI Mensal;1;mês;{bruto};{bruto}"
        )
    return "\n".join(lines) + "\n"


def _build_payment_orders_csv() -> str:
    header = (
        "op;data_pagamento;nf;beneficiario;cnpj;banco;agencia;conta;"
        "valor_pago;solicitante;aprovador;cargo_aprovador;alcada;contrato"
    )
    ops_spec = [
        ("OP-2026-01", "2026-02-05", "101", "17.200,00"),
        ("OP-2026-02", "2026-03-05", "102", "17.200,00"),
        ("OP-2026-03", "2026-04-06", "103", "17.200,00"),
        ("OP-2026-04", "2026-05-05", "104", "17.200,00"),
        ("OP-2026-05", "2026-06-05", "105", "20.640,00"),
        ("OP-2026-06", "2026-07-06", "106", "20.640,00"),
        ("OP-2026-07", "2026-08-05", "107", "20.640,00"),
        ("OP-2026-08", "2026-09-04", "108", "20.640,00"),
        ("OP-2026-09", "2026-10-05", "109", "18.920,00"),
        ("OP-2026-10", "2026-11-05", "110", "20.640,00"),
    ]
    lines = [header]
    for op, dt_pgto, nf, pago in ops_spec:
        lines.append(
            f"{op};{dt_pgto};{nf};{SUPPLIER_NAME};{SUPPLIER_CNPJ};341;1234;56789-0;"
            f"{pago};usr-fin-01;dir-fin-01;Diretor Financeiro;50.000,00;{CONTRACT_ID}"
        )
    return "\n".join(lines) + "\n"


def _build_certificates_csv() -> str:
    header = "tipo_certidao;data_emissao;data_validade;status;contrato"
    rows = [
        f"FGTS;2026-01-05;2026-12-31;Regular;{CONTRACT_ID}",
        f"FEDERAL;2026-01-05;2026-12-31;Regular;{CONTRACT_ID}",
        # CNDT vencida no meio do ano para demonstrar alerta nos pagamentos de Jul–Nov/2026
        f"TRABALHISTA;2026-01-05;2026-06-30;Vencida;{CONTRACT_ID}",
    ]
    return "\n".join([header, *rows]) + "\n"


def generate_kit(target_dir: Path = OUTPUT_DIR) -> dict[str, Path]:
    """Gera todos os documentos do kit em `target_dir` e retorna o mapa de caminhos."""
    assert is_valid_cnpj(BUYER_CNPJ), f"CNPJ contratante inválido: {BUYER_CNPJ}"
    assert is_valid_cnpj(SUPPLIER_CNPJ), f"CNPJ contratada inválido: {SUPPLIER_CNPJ}"

    target_dir.mkdir(parents=True, exist_ok=True)

    files: dict[str, bytes] = {
        "01_contrato_base_CT-2026-010.pdf": build_synthetic_pdf(
            [
                [
                    f"TERMO DE CONTRATO Nº {CONTRACT_ID}",
                    (
                        f"De um lado, {BUYER_NAME}, inscrita no CNPJ nº {BUYER_CNPJ}, "
                        "doravante denominada CONTRATANTE."
                    ),
                    (
                        f"De outro lado, {SUPPLIER_NAME}, inscrita no CNPJ nº {SUPPLIER_CNPJ}, "
                        "doravante denominada CONTRATADA."
                    ),
                    "Representante legal: João da Silva, CPF 123.456.789-09, RG 12.345.678-9.",
                    "Cláusula 1ª - Do Objeto: Prestação de serviços de Suporte de TI Mensal.",
                    "Cláusula 2ª - Da Vigência: Vigência de 01/01/2026 até 31/12/2026.",
                ],
                [
                    (
                        "Cláusula 3ª - Do Preço: O valor mensal fixo é de R$ 20.000,00 "
                        "de 01/01/2026 até 31/12/2026."
                    ),
                    (
                        "Cláusula 4ª - Das Retenções Tributárias: Incidirão sobre cada nota "
                        "fiscal: 11% de INSS e 3% de ISS."
                    ),
                    (
                        "Cláusula 5ª - Do Pagamento: O pagamento será efetuado em até "
                        "trinta dias corridos após o atesto da nota fiscal."
                    ),
                ],
            ]
        ),
        "02_primeiro_aditivo_CT-2026-010.docx": build_synthetic_docx(
            [
                (
                    f"1º Termo Aditivo ao Contrato {CONTRACT_ID}",
                    [
                        f"Contratante: {BUYER_NAME} (CNPJ {BUYER_CNPJ}).",
                        f"Contratada: {SUPPLIER_NAME} (CNPJ {SUPPLIER_CNPJ}).",
                    ],
                ),
                (
                    "Cláusula 1ª - Da Alteração de Valor",
                    [
                        (
                            f"Pelo 1º Termo Aditivo ao contrato {CONTRACT_ID}, o valor mensal "
                            "passa de R$ 20.000,00 para R$ 24.000,00 a partir de 01/05/2026."
                        )
                    ],
                ),
            ]
        ),
        "03_segundo_aditivo_CT-2026-010.pdf": build_synthetic_pdf(
            [
                [
                    f"2º Termo Aditivo ao Contrato {CONTRACT_ID} - CNPJ {SUPPLIER_CNPJ}.",
                    f"Contratada: {SUPPLIER_NAME}.",
                ],
                [
                    (
                        "Cláusula 1ª - Da Renegociação de Valor: O valor mensal passa de "
                        "R$ 24.000,00 para R$ 22.000,00 a partir de 01/09/2026."
                    ),
                ],
            ]
        ),
        "04_notas_jan_a_out_2026.csv": _build_invoices_csv().encode("utf-8"),
        "05_nota_fiscal_111_novembro.pdf": build_synthetic_pdf(
            [
                [
                    "NOTA FISCAL DE SERVIÇOS ELETRÔNICA Nº 111",
                    f"Prestador: {SUPPLIER_NAME} - CNPJ {SUPPLIER_CNPJ}",
                    f"Tomador: {BUYER_NAME} - CNPJ {BUYER_CNPJ}",
                    f"Contrato: {CONTRACT_ID}",
                    "Data de Emissão: 30/11/2026 | Competência: 11/2026",
                    "Descrição do Serviço: Suporte de TI Mensal (1 mês)",
                    "Valor Bruto dos Serviços: R$ 22.000,00",
                    "Retenção INSS (5%): R$ 1.100,00",
                    "Retenção ISS (3%): R$ 660,00",
                    "Valor Líquido da Nota: R$ 20.240,00",
                ]
            ]
        ),
        "06_ordens_pagamento_2026.csv": _build_payment_orders_csv().encode("utf-8"),
        "07_certidoes_regulares_e_vencida.csv": _build_certificates_csv().encode("utf-8"),
    }

    written: dict[str, Path] = {}
    for name, payload in files.items():
        path = target_dir / name
        path.write_bytes(payload)
        written[name] = path
    return written


if __name__ == "__main__":
    created = generate_kit()
    for _fname, fpath in created.items():
        print(f"Gerado: {fpath.relative_to(ROOT_DIR)} ({fpath.stat().st_size} bytes)")
