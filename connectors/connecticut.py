"""
Connecticut — DCP eLicense, via Portal de Dados Abertos do estado.

O estado publica TODAS as licenças do sistema eLicensing num dataset
aberto atualizado diariamente (Socrata/SODA API):

  https://data.ct.gov/resource/ngch-56tr.json
  (dataset "State Licenses and Credentials")

Isso permite verificação por número, busca por nome e listagem por tipo
sem scraping. Verificação manual oficial (tempo real):
  https://www.elicense.ct.gov/Lookup/LicenseLookup.aspx

Como os nomes das colunas do dataset podem mudar, o conector DESCOBRE
o esquema na primeira chamada (baixa 1 registro e mapeia os campos por
palavra-chave: name/status/type/expir/city/number).
"""
from __future__ import annotations

import re

import requests

from .base import BaseConnector, LicenseRecord

API = "https://data.ct.gov/resource/ngch-56tr.json"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


class ConnecticutConnector(BaseConnector):
    state = "CT"
    state_name = "Connecticut"
    agency = "DCP eLicense (via Portal de Dados Abertos data.ct.gov)"
    verify_url = "https://www.elicense.ct.gov/Lookup/LicenseLookup.aspx"

    # Tipos de contractor mais comuns no CT (o nº de licença começa com o
    # prefixo, ex.: HIC.0654321). O valor é o termo buscado no campo de tipo.
    license_types = {
        "HIC": "Home Improvement Contractor",
        "NHC": "New Home Construction Contractor",
        "MCO": "Major Contractor",
        "E1":  "Electrical Unlimited Contractor (E-1)",
        "P1":  "Plumbing Unlimited Contractor (P-1)",
        "S1":  "Heating/Cooling Unlimited Contractor (S-1)",
    }

    _fields: dict | None = None

    # ----------------------------------------------------- schema discovery

    def _discover_fields(self) -> dict:
        if self._fields:
            return self._fields
        r = requests.get(API, params={"$limit": 1}, headers=HEADERS, timeout=60)
        r.raise_for_status()
        rows = r.json()
        keys = list(rows[0].keys()) if rows else []

        def find(*words, exclude=()):
            for k in keys:
                lk = k.lower()
                if any(w in lk for w in words) and not any(e in lk for e in exclude):
                    return k
            return None

        self._fields = {
            "number": find("credential_number", "license_number", "number"),
            "name":   find("business", "name", exclude=("type", "city", "county")),
            "type":   find("credential_type", "license_type", "type", "credential"),
            "status": find("status"),
            "expires": find("expir"),
            "city":   find("city"),
            "address": find("address"),
        }
        return self._fields

    def _to_record(self, row: dict) -> LicenseRecord:
        f = self._discover_fields()
        get = lambda key: str(row.get(f.get(key) or "", "") or "").strip()
        expires = get("expires")
        if "T" in expires:                       # datas Socrata: 2026-08-31T00:00:00
            expires = expires.split("T")[0]
        return LicenseRecord(
            state="CT",
            license_number=get("number"),
            holder_name=get("name"),
            license_type=get("type"),
            raw_status=get("status"),
            expires=expires,
            address=", ".join(x for x in (get("address"), get("city")) if x),
            source="Dados abertos data.ct.gov (eLicense) — confirme em " + self.verify_url,
            extra={"city": get("city"), "raw": row},
        )

    def _query(self, params: dict) -> list[dict]:
        params = {"$limit": params.pop("$limit", 25), **params}
        r = requests.get(API, params=params, headers=HEADERS, timeout=60)
        r.raise_for_status()
        return r.json()

    # ------------------------------------------------------------------ API

    def verify_by_number(self, license_number: str) -> list[LicenseRecord]:
        q = license_number.strip()
        rows = self._query({"$q": q, "$limit": 25})
        norm = lambda s: re.sub(r"[^A-Z0-9]", "", s.upper())
        exact = [r for r in rows
                 if norm(q) in norm(str(r.get(self._discover_fields().get("number") or "", "")))]
        return [self._to_record(r) for r in (exact or rows)[:5]]

    def search_by_name(self, name: str) -> list[LicenseRecord]:
        rows = self._query({"$q": name.strip(), "$limit": 25})
        return [self._to_record(r) for r in rows]

    def search_by_type(self, type_code: str, city: str = "",
                       limit: int = 100) -> list[LicenseRecord]:
        code = type_code.upper().strip()
        if code not in self.license_types:
            raise ValueError(
                f"Tipo '{type_code}' desconhecido. Códigos: "
                + ", ".join(self.license_types)
            )
        term = self.license_types[code]
        limit = max(1, min(int(limit or 100), 500))
        f = self._discover_fields()
        tf = f.get("type")
        if tf:
            where = f"upper({tf}) like '%{term.upper()}%'"
            if city and f.get("city"):
                where += f" AND upper({f['city']}) like '%{city.upper()}%'"
            rows = self._query({"$where": where, "$limit": limit})
        else:  # fallback: full-text
            rows = self._query({"$q": term, "$limit": limit})
            if city:
                rows = [r for r in rows if city.upper() in str(r).upper()]
        return [self._to_record(r) for r in rows[:limit]]
