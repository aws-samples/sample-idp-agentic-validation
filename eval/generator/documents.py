# SPDX-License-Identifier: Apache-2.0
"""Generic synthetic documents: content documents (controls) and empty forms (templates).

All names, numbers and organizations are invented. Every page carries the watermark of a
fictitious document, except where it must stay truly blank or truly empty.
"""

from __future__ import annotations

import io
import random
from dataclasses import dataclass

from eval.generator import pdfkit

FIRST = ("Ana", "Luis", "Marta", "Carlos", "Elena", "Jorge", "Rosa", "Pedro", "Lucía", "Andrés")
LAST = ("Rivera", "Torres", "Gómez", "Pérez", "Ortiz", "Castro", "Vega", "Molina", "Navarro")
ORGS = (
    "Cooperativa Monte Verde",
    "Servicios Andinos S.A.",
    "Panadería La Ceiba",
    "Consultores del Norte",
    "Transportes Río Claro",
    "Fundación Horizonte",
)
CITIES = ("Ciudad Norte", "Villa Sol", "Puerto Azul", "San Isidro", "Valle Alto")


def person(rng: random.Random) -> str:
    return f"{rng.choice(FIRST)} {rng.choice(LAST)} {rng.choice(LAST)}"


def address(rng: random.Random) -> str:
    return f"Calle {rng.choice(LAST)} {rng.randint(1, 300)}, {rng.choice(CITIES)}"


def money(rng: random.Random) -> str:
    return f"${rng.uniform(100, 90000):,.2f}"


def _statement(rng: random.Random) -> list[list[str]]:
    lines = [
        f"{rng.choice(ORGS)} — Extracto de cuenta",
        f"Titular: {person(rng)}  Cuenta TEST-****{rng.randint(1000, 9999)}",
        f"Dirección: {address(rng)}",
        f"Período: {rng.randint(1, 28):02d}/0{rng.randint(1, 9)}/2026",
        f"Saldo anterior {money(rng)}  Depósitos {money(rng)}  Saldo final {money(rng)}",
    ]
    moves = [
        f"{d:02d}/05/2026  Pago referencia {rng.randint(10000, 99999)}  {money(rng)}"
        for d in sorted(rng.sample(range(1, 29), 8))
    ]
    return [lines + moves[:4], [*moves[4:], "Fin del extracto"]]


def _minutes(rng: random.Random) -> list[list[str]]:
    attendees = [person(rng) for _ in range(4)]
    return [
        [
            f"Minuta de la sesión ordinaria de {rng.choice(ORGS)}",
            f"Fecha de la sesión: {rng.randint(1, 28):02d}/03/2026, lugar: {rng.choice(CITIES)}",
            "Asistentes: " + ", ".join(attendees),
            "Orden del día: aprobación del presupuesto y elección de la directiva.",
            f"Acuerdo uno: se aprueba el presupuesto anual por {money(rng)}.",
            f"Acuerdo dos: se elige a {attendees[0]} como presidente.",
            "Sin más asuntos que tratar se levanta la sesión.",
        ]
    ]


def _audit(rng: random.Random) -> list[list[str]]:
    return [
        [
            "Informe del auditor independiente",
            f"A la junta directiva de {rng.choice(ORGS)}",
            "Hemos auditado los estados financieros al 31 de diciembre de 2025.",
            "En nuestra opinión, los estados financieros presentan razonablemente la situación.",
            f"Total de activos {money(rng)}  Total de pasivos {money(rng)}",
            f"Firma auditora: Auditores {rng.choice(LAST)} y Asociados, {rng.choice(CITIES)}",
        ]
    ]


CONTENT_KINDS = (_statement, _minutes, _audit)


def content_pdf(rng: random.Random, key: str) -> tuple[bytes, list[str]]:
    """A document with content. Returns the PDF and the text of each page."""
    pages = rng.choice(CONTENT_KINDS)(rng)
    buf = io.BytesIO()
    c = pdfkit.new_canvas(buf)
    for lines in pages:
        c.setFont("Helvetica", 10)
        y = 720
        for line in lines:
            c.drawString(72, y, line)
            y -= 18
        pdfkit.watermark(c)
        c.showPage()
    c.save()
    return buf.getvalue(), [" ".join(p) for p in pages]


# --- forms --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FormSpec:
    form_id: str
    title: str
    labels: tuple[str, ...]


FORMS = (
    FormSpec(
        "SUPPLIER_REGISTRATION",
        "Formulario de registro de proveedores",
        (
            "Nombre o razón social de la empresa",
            "Número de identificación tributaria",
            "Dirección física completa y código postal",
            "Teléfono de contacto",
            "Correo electrónico del contacto principal",
            "Nombre del representante legal",
            "Cargo del representante",
            "Firma del representante y fecha",
        ),
    ),
    FormSpec(
        "MEMBERSHIP_APPLICATION",
        "Solicitud de membresía de socio",
        (
            "Nombre completo del solicitante",
            "Documento de identidad número",
            "Fecha de nacimiento del solicitante",
            "Dirección de residencia actual",
            "Ocupación o actividad económica",
            "Ingreso mensual aproximado",
            "Referencias personales nombre y teléfono",
            "Firma del solicitante y fecha",
        ),
    ),
    FormSpec(
        "EXPENSE_CLAIM",
        "Formulario de reembolso de gastos",
        (
            "Nombre del empleado que solicita",
            "Departamento o área de trabajo",
            "Descripción detallada del gasto realizado",
            "Fecha en que se realizó el gasto",
            "Monto total solicitado en moneda local",
            "Número de factura o comprobante",
            "Aprobado por el supervisor inmediato",
            "Firma del empleado y fecha",
        ),
    ),
)


def _form_values(rng: random.Random) -> list[str]:
    return [
        rng.choice(ORGS),
        f"TAX-{rng.randint(100, 999)}-{rng.randint(10000, 99999)}",
        address(rng),
        f"555-{rng.randint(1000, 9999)}",
        "contacto@ejemplo.test",
        person(rng),
        rng.choice(["Presidente", "Gerente", "Tesorero"]),
        f"{rng.randint(1, 28):02d}/04/2026",
    ]


def form_pdf(
    form: FormSpec,
    rng: random.Random,
    *,
    filled: bool = False,
    signature: bool = False,
) -> tuple[bytes, str]:
    """The form (empty by default). Returns the PDF and its text (what OCR would read)."""
    values = _form_values(rng) if filled else []
    buf = io.BytesIO()
    c = pdfkit.new_canvas(buf)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 730, form.title)
    c.setFont("Helvetica", 10)
    words = [form.title]
    for i, label in enumerate(form.labels):
        y = 690 - i * 56
        c.drawString(72, y, label)
        c.line(72, y - 20, 540, y - 20)
        words.append(label)
        if filled:
            c.drawString(80, y - 16, values[i])
            words.append(values[i])
    if signature:
        pdfkit.signature(c, 320, 260, 140, rng)
    c.showPage()
    c.save()
    return buf.getvalue(), " ".join(words)
