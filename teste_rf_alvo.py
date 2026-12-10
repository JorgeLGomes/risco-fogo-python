# -*- coding: utf-8 -*-
"""Teste da janela-alvo (--alvo) do rf_previsto.py — previsão sazonal.

Cenário: rodada do BESM de 01/06/2026 e risco de fogo agregado no
trimestre-alvo SON (01/09 a 30/11/2026).

  1. Interpretação das janelas (siglas com e sem ano, virada de ano,
     meses, intervalos de datas, erros).
  2. Ponta a ponta com o BESM sintético no layout "serie": 91 RF diários
     de 01/09 a 30/11, sem nenhum dia fora da janela, e os agregados
     RF.PREV.MEDIA.SON2026.nc e RF.PREV.FREQ0.7.SON2026.nc conferidos
     contra o cálculo direto (nanmean e contagem de dias >= 0,7).
  3. --so-agrega com --percentil 90 sobre os diários já existentes.
"""

import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys

import numpy as np
import xarray as xr

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import rf_previsto  # noqa: E402

# ==========================================================================
# 1. Interpretação das janelas
# ==========================================================================
R = dt.datetime(2026, 6, 1)
P = rf_previsto.parse_janela_alvo
D = dt.datetime

assert P("SON", R) == (D(2026, 9, 1), D(2026, 11, 30), "SON2026")
assert P("son", R) == (D(2026, 9, 1), D(2026, 11, 30), "SON2026")
assert P("DJF", R) == (D(2026, 12, 1), D(2027, 2, 28), "DJF2026")
assert P("JJA", R) == (D(2027, 6, 1), D(2027, 8, 31), "JJA2027")   # já começou
assert P("JJA2026", R) == (D(2026, 6, 1), D(2026, 8, 31), "JJA2026")
assert P("SON", D(2026, 10, 15))[2] == "SON2027"
assert P("JJAS", R)[:2] == (D(2027, 6, 1), D(2027, 9, 30))
assert P("NDJ", R)[:2] == (D(2026, 11, 1), D(2027, 1, 31))
assert P("DJF2027", R)[:2] == (D(2027, 12, 1), D(2028, 2, 29))      # bissexto
assert P("202609-202611", R) == (D(2026, 9, 1), D(2026, 11, 30),
                                  "202609-202611")
assert P("202610", R) == (D(2026, 10, 1), D(2026, 10, 31), "202610")
assert P("20260915-20261015", R) == (D(2026, 9, 15), D(2026, 10, 15),
                                      "20260915-20261015")
for ruim in ("SOM", "XYZ", "2026", "20261130-20260901", "SON26"):
    try:
        P(ruim, R)
    except argparse.ArgumentTypeError:
        continue
    raise AssertionError(f"deveria rejeitar '{ruim}'")

ns = argparse.Namespace(alvo="SON", passo=None)
prev, ini, fim, rot = rf_previsto.previsoes_janela_alvo(ns, R)
assert len(prev) == 91 and prev[0] == D(2026, 9, 1) and prev[-1] == D(2026, 11, 30)
# janela que começa antes da rodada: dias <= rodada descartados
ns = argparse.Namespace(alvo="JJA2026", passo=None)
prev = rf_previsto.previsoes_janela_alvo(ns, R)[0]
assert prev[0] == D(2026, 6, 2) and len(prev) == 91
print("Teste 1 (interpretação das janelas-alvo) ok")

# ==========================================================================
# 2. Ponta a ponta: BESM de 01/06 -> SON
# ==========================================================================
BASE = "/tmp/teste_rf_alvo"
DATA_FINAL = "20260601"
HOJE = dt.datetime.strptime(DATA_FINAL, "%Y%m%d")
MODELO = DATA_FINAL + "00"
shutil.rmtree(BASE, ignore_errors=True)
rng = np.random.default_rng(11)

lat = np.arange(-20.0, -15.9, 0.5)
lon = np.arange(-60.0, -55.9, 0.5)


def grava(caminho, variaveis, coords):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    xr.Dataset(variaveis, coords=coords).to_netcdf(caminho)


# IMERG: 119 dias antes da rodada
for i in range(119):
    d = HOJE - dt.timedelta(days=119 - i)
    ymd = d.strftime("%Y%m%d")
    grava(f"{BASE}/data/output/2.2/Precipitation-2_2/{ymd[:4]}/{ymd[4:6]}/"
          f"INPE_FireRiskModel_2.2_Precipitation_{ymd}.nc",
          {"prec": (("time", "lat", "lon"),
                    rng.gamma(0.7, 4.0, (1, lat.size, lon.size)).astype(np.float32))},
          {"time": [np.datetime64(d.strftime("%Y-%m-%d"))],
           "lat": lat, "lon": lon})

# BESM no layout "serie": diário de 02/06 a 31/12
n = (dt.datetime(2026, 12, 31) - HOJE).days
tempos = [HOJE + dt.timedelta(days=i + 1) for i in range(n)]
for nome, var, dados in (
        ("tmp_prec.nc", "prec", rng.gamma(0.6, 4.0, (n, lat.size, lon.size))),
        ("tmp_t2mt.nc", "t2mt", rng.uniform(290, 306, (n, lat.size, lon.size))),
        ("tmp_rsmt.nc", "rsmt", rng.uniform(30, 95, (n, lat.size, lon.size)))):
    grava(f"{BASE}/data/output/2.2/BESM/netcdf/{MODELO}/{nome}",
          {var: (("time", "lat", "lon"), dados.astype(np.float32))},
          {"time": [np.datetime64(t.strftime("%Y-%m-%dT%H")) for t in tempos],
           "lat": lat, "lon": lon})


def roda(*extras):
    cmd = [sys.executable, os.path.join(AQUI, "rf_previsto.py"),
           "--base", BASE, "--data-final", DATA_FINAL, "--fonte", "besm",
           "--sem-vegetacao", "--sem-topografia", "--sem-tif",
           "--jobs", "4"] + list(extras)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    return r


r = roda("--alvo", "SON")
assert "SON2026 (20260901 a 20261130; 91 previsões" in r.stdout, r.stdout

dir_saida = (f"{BASE}/data/output/2.2/RF_PREV_BESM_SEMVEG_SEMTOPO/netcdf/"
             f"{MODELO}")
arquivos = sorted(os.listdir(dir_saida))
diarios = [a for a in arquivos if a.startswith("RF.PREV.2")]
assert len(diarios) == 91, len(diarios)
assert diarios[0] == "RF.PREV.2026090100.nc", diarios[0]
assert diarios[-1] == "RF.PREV.2026113000.nc", diarios[-1]
assert "RF.PREV.MEDIA.SON2026.nc" in arquivos, arquivos
assert "RF.PREV.FREQ0.7.SON2026.nc" in arquivos, arquivos


def campo(caminho, var=None):
    with xr.open_dataset(caminho, decode_times=False) as ds:
        v = ds[var or list(ds.data_vars)[0]].values[0].astype(np.float64)
        attrs = dict(ds.attrs)
        nomes = list(ds.data_vars)
    return np.where(v <= -998, np.nan, v), attrs, nomes


pilha = np.stack([campo(os.path.join(dir_saida, a))[0] for a in diarios])

media, attrs, _ = campo(os.path.join(dir_saida, "RF.PREV.MEDIA.SON2026.nc"))
assert attrs.get("agregacao") == "media"
assert attrs.get("dias_agregados") == "91", attrs
esperado = np.round(np.nanmean(pilha, axis=0), 2)
assert np.allclose(media, esperado, equal_nan=True, atol=1e-6)

arq_freq = os.path.join(dir_saida, "RF.PREV.FREQ0.7.SON2026.nc")
_, _, nomes = campo(arq_freq)
# limiar com folga de float32 (0.7 gravado como 0.69999999)
cont = (pilha >= 0.7 - 1e-6).sum(axis=0)
obtidos = [campo(arq_freq, nm)[0] for nm in nomes]
assert any(np.allclose(o, cont, equal_nan=True) for o in obtidos), nomes
pct = 100.0 * cont / np.isfinite(pilha).sum(axis=0)
assert any(np.allclose(o, pct, equal_nan=True, atol=0.6) for o in obtidos)
print(f"Teste 2 (BESM 01/06 -> SON: 91 dias, média {np.nanmean(media):.2f}, "
      f"{np.nanmean(pct):.0f}% dos dias >= 0,7) ok")

# ==========================================================================
# 3. --so-agrega com percentil sobre a mesma janela
# ==========================================================================
roda("--alvo", "SON2026", "--so-agrega", "--percentil", "90")
p90, _, _ = campo(os.path.join(dir_saida, "RF.PREV.P90.SON2026.nc"))
assert np.isfinite(p90).any()
assert np.nanmax(p90 - np.nanmax(pilha, axis=0)) <= 1e-6
print("Teste 3 (--so-agrega + percentil 90 em SON2026) ok")

print()
print("TODOS OS TESTES DA JANELA-ALVO PASSARAM")
