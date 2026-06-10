"""
Flórida — DBPR (Department of Business and Professional Regulation)

Estratégia: em vez de raspar o site, baixamos os EXTRATOS OFICIAIS em CSV
que o próprio DBPR publica (atualizados periodicamente) e consultamos
localmente. É mais rápido, não quebra com mudança de layout do site e
não corre risco de bloqueio.

Extratos de construção (Construction Industry Licensing Board):
  http://www.myfloridalicense.com/dbpr/sto/file_download/extracts/CONSTRUCTIONLICENSE_1.csv
  (pode haver _2, _3... — o código tenta em sequência até dar 404)

Verificação manual oficial (tempo real):
  https://www.myfloridalicense.com/portalsearches/VerifyLicensee

OBS: os CSVs do DBPR vêm SEM cabeçalho (ASCII, quote/comma delimited).
O layout oficial está documentado em "Download File Layout Information"
na página de Public Records do DBPR. O mapeamento FIELD_LAYOUT abaixo
segue o layout padrão de licenciados — se notar campos trocados,
ajuste a lista conforme o documento oficial.
"""
from __future__ import annotations

import csv
import re
import io
import os
import time
import unicodedata

import requests

from .base import BaseConnector, LicenseRecord

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "cache")
CACHE_MAX_AGE_HOURS = 24

EXTRACT_URL = "https://www2.myfloridalicense.com/sto/file_download/extracts/CONSTRUCTIONLICENSE_{n}.csv"
MAX_PARTS = 12  # tenta CONSTRUCTIONLICENSE_1.csv ... _12.csv até dar 404

# Layout típico dos extratos de licenciados do DBPR (confira com o
# "Download File Layout Information" oficial e ajuste se necessário):
FIELD_LAYOUT = [
    "board_number",     # 0
    "occupation_code",  # 1
    "licensee_name",    # 2  - nome do licenciado
    "dba_name",         # 3  - nome fantasia (Doing Business As)
    "class_code",       # 4
    "address1",         # 5
    "address2",         # 6
    "address3",         # 7
    "city",             # 8
    "state",            # 9
    "zip",              # 10
    "county_code",      # 11
    "license_number",   # 12 - número da licença
    "primary_status",   # 13 - Current / ...
    "secondary_status", # 14 - Active / Inactive / ...
    "original_date",    # 15
    "effective_date",   # 16
    "expiration_date",  # 17
    "blank",            # 18
    "renewal_period",   # 19
    "alternate_lic",    # 20
]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).upper().strip()


class FloridaConnector(BaseConnector):
    state = "FL"
    state_name = "Florida"
    agency = "DBPR — Construction Industry Licensing Board"
    verify_url = "https://www.myfloridalicense.com/portalsearches/VerifyLicensee"

    # Prefixos de licença do CILB (o tipo está no início do nº da licença).
    # "Certified" (C...) vale no estado inteiro; "Registered" (R...) só vale
    # nas jurisdições locais onde o contractor tem competency.
    license_types = {
        "CGC": "General Contractor (Certified)",
        "RG":  "General Contractor (Registered)",
        "CBC": "Building Contractor (Certified)",
        "RB":  "Building Contractor (Registered)",
        "CRC": "Residential Contractor (Certified)",
        "RR":  "Residential Contractor (Registered)",
        "CCC": "Roofing Contractor (Certified)",
        "RC":  "Roofing Contractor (Registered)",
        "CFC": "Plumbing Contractor (Certified)",
        "RF":  "Plumbing Contractor (Registered)",
        "CAC": "Air Conditioning / HVAC (Certified)",
        "RA":  "Air Conditioning / HVAC (Registered)",
        "CPC": "Pool/Spa Contractor (Certified)",
        "RP":  "Pool/Spa Contractor (Registered)",
        "CUC": "Underground Utility (Certified)",
        "SCC": "Specialty Contractor (Certified)",
    }

    # ------------------------------------------------------------------ cache

    def _cache_path(self, n: int) -> str:
        return os.path.join(CACHE_DIR, f"FL_construction_{n}.csv")

    def _looks_like_csv(self, data: bytes) -> bool:
        head = data[:300].lstrip().lower()
        return bool(head) and not head.startswith(b"<") and b"<html" not in head

    def _download_extracts(self, force: bool = False) -> list[str]:
        """Baixa (ou reaproveita do cache) os arquivos de extrato. Retorna paths."""
        os.makedirs(CACHE_DIR, exist_ok=True)
        paths = []
        for n in range(1, MAX_PARTS + 1):
            path = self._cache_path(n)
            fresh = (
                os.path.exists(path)
                and (time.time() - os.path.getmtime(path)) < CACHE_MAX_AGE_HOURS * 3600
            )
            if fresh and not force:
                with open(path, "rb") as f:
                    if self._looks_like_csv(f.read(300)):   # cache pode ter lixo HTML
                        paths.append(path)
                        continue
            url = EXTRACT_URL.format(n=n)
            try:
                r = requests.get(url, timeout=180, headers={"User-Agent": "Mozilla/5.0"})
            except requests.RequestException as e:
                if os.path.exists(path):          # sem rede? usa cache velho
                    paths.append(path)
                    continue
                if n == 1:
                    raise RuntimeError(f"Falha ao baixar extrato da Flórida: {e}")
                break
            # fim da sequência OU resposta que não é CSV (página HTML de erro/redirect)
            if r.status_code == 404 or len(r.content) < 100 or not self._looks_like_csv(r.content):
                if n == 1:
                    raise RuntimeError(
                        "O DBPR não retornou o arquivo CSV esperado (a URL dos "
                        "extratos pode ter mudado de novo). Confira em "
                        "https://www2.myfloridalicense.com/construction-industry/public-records/"
                    )
                break
            r.raise_for_status()
            with open(path, "wb") as f:
                f.write(r.content)
            paths.append(path)
        if not paths:
            raise RuntimeError(
                "Nenhum extrato da Flórida disponível. Verifique a URL em "
                "https://www2.myfloridalicense.com/construction-industry/public-records/"
            )
        return paths

    # ------------------------------------------------------------------ parse

    def _rows(self):
        for path in self._download_extracts():
            with open(path, "r", encoding="latin-1", errors="replace", newline="") as f:
                for row in csv.reader(f):
                    if not row or len(row) < 5:
                        continue
                    yield row

    def _row_to_record(self, row: list[str]) -> LicenseRecord:
        d = {FIELD_LAYOUT[i]: row[i].strip() for i in range(min(len(row), len(FIELD_LAYOUT)))}
        # fallback: se o layout estiver deslocado, tenta achar o nº de licença
        lic = d.get("license_number", "")
        status = ", ".join(x for x in (d.get("primary_status"), d.get("secondary_status")) if x)
        addr = ", ".join(x for x in (d.get("address1"), d.get("city"),
                                     d.get("state"), d.get("zip")) if x)
        return LicenseRecord(
            state="FL",
            license_number=lic,
            holder_name=d.get("licensee_name", "") or d.get("dba_name", ""),
            license_type=d.get("rank", ""),
            raw_status=status,
            expires=d.get("expiration_date", ""),
            address=addr,
            source="Extrato oficial DBPR (CSV) — confirme em " + self.verify_url,
            extra={"dba": d.get("dba_name", ""), "county": d.get("county", ""),
                   "city": d.get("city", ""), "raw_row": row},
        )

    # ------------------------------------------------------------------ API

    def verify_by_number(self, license_number: str) -> list[LicenseRecord]:
        q = _norm(license_number).replace(" ", "")
        out = []
        for row in self._rows():
            # procura o número em qualquer coluna (robusto a mudança de layout)
            if any(_norm(c).replace(" ", "") == q for c in row):
                out.append(self._row_to_record(row))
                if len(out) >= 5:
                    break
        return out

    def search_by_name(self, name: str) -> list[LicenseRecord]:
        q = _norm(name)
        out = []
        for row in self._rows():
            joined = _norm(" ".join(row[:6]))
            if q in joined:
                out.append(self._row_to_record(row))
                if len(out) >= 25:
                    break
        return out

    def search_by_type(self, type_code: str, city: str = "",
                       limit: int = 100) -> list[LicenseRecord]:
        """Lista licenças pelo prefixo do tipo (ex.: CGC = general contractor).

        O nº de licença nos extratos começa com o prefixo do tipo
        (ex.: CGC061234), então filtramos a coluna que casar com
        ^PREFIXO + dígitos — robusto mesmo se o layout das colunas mudar.
        """
        prefix = _norm(type_code).replace(" ", "")
        if prefix not in self.license_types:
            raise ValueError(
                f"Tipo '{type_code}' desconhecido. Use um destes códigos: "
                + ", ".join(self.license_types)
            )
        pat = re.compile(rf"^{prefix}\d+$")
        city_q = _norm(city)
        limit = max(1, min(int(limit or 100), 500))
        out = []
        for row in self._rows():
            if not any(pat.match(_norm(c).replace(" ", "")) for c in row):
                continue
            if city_q and city_q not in _norm(" ".join(row)):
                continue
            rec = self._row_to_record(row)
            rec.license_type = self.license_types[prefix]
            out.append(rec)
            if len(out) >= limit:
                break
        return out
