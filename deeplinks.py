"""
Connecticut — DCP eLicense, via Portal de Dados Abertos do estado.

Dataset aberto com TODAS as licenças do eLicensing, atualizado diariamente
(Socrata/SODA API):  https://data.ct.gov/resource/ngch-56tr.json

Esquema real do dataset (colunas):
  credential_id, name, type, business_name, dba, full_credential_code,
  credential_type, credential_number, credential_subcategory, credential,
  status, status_reason, active, issue_date, effective_date,
  expiration_date, address, city, state, zip, record_refreshed_on, geocode

Onde:
  - full_credential_code = "HIC.0654321" (código completo)
  - credential_type      = "HIC" (prefixo do tipo)
  - credential           = nome legível do tipo
  - status / status_reason = "ACTIVE" / "CURRENT", "CLOSED" etc.

Verificação manual oficial (tempo real):
  https://www.elicense.ct.gov/Lookup/LicenseLookup.aspx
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

    # código (= credential_type no dataset) -> termo legível pra busca textual
    license_types = {
        "HIC": "Home Improvement Contractor",
        "NHC": "New Home Construction Contractor",
        "MCO": "Major Contractor",
        "ELC": "Electrical Contractor",
        "PLM": "Plumbing Contractor",
        "HTG": "Heating/Cooling Contractor",
    }

    # ------------------------------------------------------------------ http

    def _query(self, params: dict) -> list[dict]:
        params = {"$limit": params.pop("$limit", 25), **params}
        r = requests.get(API, params=params, headers=HEADERS, timeout=60)
        r.raise_for_status()
        return r.json()

    def _to_record(self, row: dict) -> LicenseRecord:
        get = lambda k: str(row.get(k, "") or "").strip()
        expires = get("expiration_date")
        if "T" in expires:                       # datas Socrata: 2026-08-31T00:00:00
            expires = expires.split("T")[0]
        status = ", ".join(x for x in (get("status"), get("status_reason")) if x)
        # remove duplicata tipo "ACTIVE, ACTIVE"
        parts = [p.strip() for p in status.split(",")]
        status = ", ".join(dict.fromkeys(parts))
        name = get("business_name") or get("name") or get("dba")
        ltype = ", ".join(x for x in (get("credential"),
                                      get("credential_subcategory")) if x)
        return LicenseRecord(
            state="CT",
            license_number=get("full_credential_code") or get("credential_number"),
            holder_name=name,
            license_type=ltype or get("credential_type"),
            raw_status=status,
            expires=expires,
            address=", ".join(x for x in (get("address"), get("city"),
                                          get("state"), get("zip")) if x),
            source="Dados abertos data.ct.gov (eLicense) — confirme em " + self.verify_url,
            extra={"city": get("city"), "dba": get("dba"),
                   "active_flag": get("active")},
        )

    # ------------------------------------------------------------------ API

    def verify_by_number(self, license_number: str) -> list[LicenseRecord]:
        q = license_number.strip().upper().replace("'", "")
        norm = lambda s: re.sub(r"[^A-Z0-9]", "", s.upper())
        # tenta match exato no código completo (ex.: HIC.0654321)
        rows = self._query({"$where": f"upper(full_credential_code)='{q}'",
                            "$limit": 5})
        if not rows:
            digits = re.sub(r"\D", "", q)
            if digits:
                rows = self._query(
                    {"$where": f"credential_number='{digits.lstrip('0') or digits}' "
                               f"OR credential_number='{digits}'",
                     "$limit": 10})
        if not rows:  # último recurso: full-text
            rows = [r for r in self._query({"$q": q, "$limit": 25})
                    if norm(q) in norm(str(r.get("full_credential_code", "")))]
        return [self._to_record(r) for r in rows[:5]]

    def search_by_name(self, name: str) -> list[LicenseRecord]:
        t = name.strip().upper().replace("'", "")
        rows = self._query(
            {"$where": (f"upper(name) like '%{t}%' "
                        f"OR upper(business_name) like '%{t}%' "
                        f"OR upper(dba) like '%{t}%'"),
             "$limit": 25})
        if not rows:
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
        term = self.license_types[code].upper().replace("'", "")
        limit = max(1, min(int(limit or 100), 500))
        where = (f"(upper(credential_type)='{code}' "
                 f"OR upper(credential) like '%{term}%')")
        if city:
            where += f" AND upper(city) like '%{city.upper().replace(chr(39), '')}%'"
        rows = self._query({"$where": where, "$limit": limit,
                            "$order": "expiration_date DESC"})
        return [self._to_record(r) for r in rows[:limit]]
