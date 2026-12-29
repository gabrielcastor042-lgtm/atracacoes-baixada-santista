"""
Clima atual do Guarujá, usado pela cena do cabeçalho do site.

Duas fontes públicas, sem chave:
  1. METAR da Base Aérea de Santos (SBST), que fica no Guarujá: medição
     real, de hora em hora, distribuída pelo aviationweather.gov (NOAA). A
     base só emite boletim das 8h às 18h, mais ou menos.
  2. Fora desse horário (ou se o METAR falhar), a previsão do INMET pro
     município, por período do dia. É previsão, não medição, então a
     descrição diz isso e só mostramos chuva quando ela não é "possível"
     ou "isolada".

Consultado pelo servidor (e não pelo navegador) porque o serviço do METAR
não libera CORS. O resultado fica em memória por alguns minutos.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, Optional

import requests

from .timezone import agora_brasilia

logger = logging.getLogger("clima")

URL_METAR = "https://aviationweather.gov/api/data/metar?ids=SBST&format=json&hours=3"
URL_INMET = "https://apiprevmet3.inmet.gov.br/previsao/3518701"  # código IBGE do Guarujá

_VALIDADE_CACHE = 600  # segundos
_IDADE_MAX_METAR = 100 * 60  # segundos; passou disso, a base já fechou
_NUVENS = {"FEW": 0.2, "SCT": 0.42, "BKN": 0.75, "OVC": 1.0, "OVX": 1.0, "VV": 1.0}

_trava = threading.Lock()
_cache: Dict[str, Any] = {"ate": 0.0, "clima": None}


def interpretar_metar(m: Dict[str, Any]) -> Dict[str, Any]:
    nuvens = max([_NUVENS.get(c.get("cover"), 0.0) for c in m.get("clouds") or []] or [0.0])
    # "VC..." é fenômeno nas redondezas, não no local.
    tempo = " ".join(t for t in (m.get("wxString") or "").split() if not t.startswith("VC"))
    chuva, nevoa = 0.0, 0.0

    if "TS" in tempo:
        chuva, texto = 1.0, "trovoada"
    elif "RA" in tempo or "SH" in tempo:
        chuva = 1.0 if "+" in tempo else 0.35 if "-" in tempo else 0.65
        texto = "chuva forte" if "+" in tempo else "chuva fraca" if "-" in tempo else "chuva"
    elif "DZ" in tempo:
        chuva, texto = 0.3, "garoa"
    elif "FG" in tempo:
        nevoa, texto = 1.0, "neblina"
    elif re.search(r"\b(BR|HZ)\b", tempo):
        nevoa, texto = 0.3, "névoa"
    elif nuvens >= 1:
        texto = "nublado"
    elif nuvens >= 0.7:
        texto = "muitas nuvens"
    elif nuvens >= 0.4:
        texto = "parcialmente nublado"
    elif nuvens > 0:
        texto = "poucas nuvens"
    else:
        texto = "céu limpo"

    if chuva:
        nuvens = max(nuvens, 0.92)
    return {
        "temperatura": m.get("temp"), "descricao": texto, "nuvens": nuvens, "chuva": chuva,
        "nevoa": nevoa, "vento": round((m.get("wspd") or 0) * 1.852), "fonte": "Base Aérea de Santos",
    }


def interpretar_inmet(resumo: str) -> Dict[str, Any]:
    r = resumo.lower()
    chuva = 0.55 if "chuva" in r and "possib" not in r and "isolad" not in r else 0.0
    nevoa = 1.0 if "nevoeiro" in r else 0.0
    if "encoberto" in r or ("nublado" in r and "parcial" not in r):
        nuvens = 0.95
    elif "muitas nuvens" in r:
        nuvens = 0.75
    elif "poucas nuvens" in r:
        nuvens = 0.2
    elif "claro" in r or "limpo" in r:
        nuvens = 0.05
    else:
        nuvens = 0.5
    return {
        "temperatura": None, "descricao": f"previsão: {resumo[:1].lower()}{resumo[1:]}",
        "nuvens": max(nuvens, 0.92) if chuva else nuvens, "chuva": chuva, "nevoa": nevoa,
        "vento": 10, "fonte": "INMET",
    }


def _consultar_metar() -> Optional[Dict[str, Any]]:
    resp = requests.get(URL_METAR, timeout=10)
    resp.raise_for_status()
    # Sem boletim no período o serviço devolve corpo vazio (204).
    boletins = resp.json() if resp.text.strip() else []
    if not boletins:
        return None
    ultimo = max(boletins, key=lambda b: b["obsTime"])
    if time.time() - ultimo["obsTime"] > _IDADE_MAX_METAR:
        return None
    return interpretar_metar(ultimo)


def _consultar_inmet() -> Optional[Dict[str, Any]]:
    resp = requests.get(URL_INMET, timeout=10)
    resp.raise_for_status()
    agora = agora_brasilia()
    dia = next(iter(resp.json().values())).get(agora.strftime("%d/%m/%Y")) or {}
    periodo = "manha" if agora.hour < 12 else "tarde" if agora.hour < 18 else "noite"
    resumo = (dia.get(periodo) or {}).get("resumo")
    return interpretar_inmet(resumo) if resumo else None


def clima_atual() -> Optional[Dict[str, Any]]:
    """Clima de agora, ou None se nenhuma das fontes respondeu."""
    with _trava:
        if time.time() < _cache["ate"]:
            return _cache["clima"]
        clima = None
        for consultar in (_consultar_metar, _consultar_inmet):
            try:
                clima = consultar()
            except Exception:  # noqa: BLE001
                logger.warning("Falha em %s", consultar.__name__, exc_info=True)
            if clima:
                break
        _cache.update(clima=clima, ate=time.time() + _VALIDADE_CACHE)
        return clima
