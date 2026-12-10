# -*- coding: utf-8 -*-
"""Teste de ponta a ponta do rf_observado.py: banco IMERG + ERA5
sintéticos -> RF.OBS diários, incluindo períodos (--dias/--semanas/--meses),
--simular, dias incompletos pulados e modo sem arquivos estáticos."""

import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import xarray as xr

import rf_config

TMP = tempfile.mkdtemp(prefix="teste_rfobs_")
BASE = os.path.join(TMP, "base")
FIM = dt.datetime(2026, 7, 31)
HORA = 18

LAT = np.linspace(-40.0, 20.0, 31)
LON = np.linspace(-80.0, -35.0, 25)


def _grava(caminho, variaveis, quando):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    ds = xr.Dataset(
        {n: (("time", "lat", "lon"), d[np.newaxis].astype(np.float32))
         for n, d in variaveis.items()},
        coords={"time": [quando], "lat": LAT, "lon": LON},
    )
    ds.to_netcdf(caminho)


def prepara_bancos(n_dias_rf=5):
    rng = np.random.default_rng(7)
    caminhos = rf_config.padrao()["caminhos"]
    # IMERG: 120 dias antes do primeiro dia analisado até FIM
    primeiro = FIM - dt.timedelta(days=n_dias_rf - 1 + 119)
    d = primeiro
    while d <= FIM:
        prec = rng.gamma(1.2, 4.0, (LAT.size, LON.size))
        _grava(rf_config.caminho_imerg(BASE, caminhos, d),
               {"prec": prec}, d)
        d += dt.timedelta(days=1)
    # ERA5: só os dias analisados (o penúltimo fica FALTANDO de propósito)
    for k in range(n_dias_rf):
        dia = FIM - dt.timedelta(days=k)
        if k == 1:
            continue                                # dia incompleto
        quando = dia.replace(hour=HORA)
        t2m = rng.uniform(290.0, 308.0, (LAT.size, LON.size))
        ur = rng.uniform(20.0, 90.0, (LAT.size, LON.size))
        _grava(rf_config.caminho_era5(BASE, caminhos, quando, HORA),
               {"TEMP2m": t2m, "RH2m": ur}, quando)
    return caminhos


def roda(*extra):
    cmd = [sys.executable, "rf_observado.py", "--base", BASE,
           "--de", (FIM - dt.timedelta(days=4)).strftime("%Y%m%d"),
           "--ate", FIM.strftime("%Y%m%d"),
           "--sem-vegetacao", "--sem-topografia", "--sem-tif",
           "--jobs", "2", *extra]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return r.returncode, r.stdout + r.stderr


def teste_simular():
    rc, out = roda("--simular")
    assert rc == 0, out
    assert "4 dia(s) prontos, 1 incompletos" in out, out
    assert "prepara_era5" in out
    print("--simular lista dias prontos e incompletos ok")


def teste_calculo():
    rc, out = roda()
    assert rc == 0, out
    assert "4 dia(s) calculados, 0 erro(s), 1 pulado(s)" in out, out
    dir_out = f"{BASE}/data/output/2.2/RF_OBS_SEMVEG_SEMTOPO/netcdf"
    arquivos = sorted(os.listdir(dir_out))
    assert len(arquivos) == 4, arquivos
    assert arquivos[0].startswith("RF.OBS.") and \
        arquivos[0].endswith("18.nc")
    with xr.open_dataset(os.path.join(dir_out, arquivos[-1]),
                         decode_times=False) as ds:
        var = list(ds.data_vars)[0]
        rf = ds[var].values
        assert rf.shape[-2:] == (LAT.size, LON.size)   # grade da precip
        assert np.nanmin(rf) >= 0.0 and np.nanmax(rf) <= 1.0
        assert "DESLIGADO" in ds.attrs.get("fator_vegetacao", "")
    print("RF observado calculado (4 dias; valores em [0,1]; "
          "dia sem ERA5 pulado) ok")


def teste_periodos():
    import rf_observado

    class A:
        de = ate = None
        data_final = FIM.strftime("%Y%m%d")
        dias = semanas = meses = None

    A.dias = 7
    i, f = rf_observado.resolve_periodo(A)
    assert (f - i).days + 1 == 7 and f == FIM
    A.dias, A.semanas = None, 2
    i, f = rf_observado.resolve_periodo(A)
    assert (f - i).days + 1 == 14
    A.semanas, A.meses = None, 2
    i, f = rf_observado.resolve_periodo(A)
    assert i == dt.datetime(2026, 6, 1) and f == FIM   # 2 meses-calendário
    A.meses = None
    A.de, A.ate = "20260601", "20260630"
    i, f = rf_observado.resolve_periodo(A)
    assert (f - i).days + 1 == 30
    print("Períodos (--dias/--semanas/--meses/--de+--ate) ok")




def teste_agregacoes():
    """--media, --media-mensal e --mergetime sobre os diários existentes."""
    dir_out = f"{BASE}/data/output/2.2/RF_OBS_SEMVEG_SEMTOPO/netcdf"
    cmd = [sys.executable, "rf_observado.py", "--base", BASE,
           "--de", (FIM - dt.timedelta(days=4)).strftime("%Y%m%d"),
           "--ate", FIM.strftime("%Y%m%d"),
           "--sem-vegetacao", "--sem-topografia", "--so-agrega",
           "--media", "--media-mensal", "--mergetime"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out

    ini = (FIM - dt.timedelta(days=4)).strftime("%Y%m%d")
    media = os.path.join(dir_out, f"RF.OBS.MEDIA.{ini}-{FIM:%Y%m%d}.nc")
    mensal = os.path.join(dir_out, f"RF.OBS.MEDIA.{FIM:%Y%m}.nc")
    serie = os.path.join(dir_out, f"RF.OBS.SERIE.{ini}-{FIM:%Y%m%d}.nc")
    for arq in (media, mensal, serie):
        assert os.path.exists(arq), arq

    # a média confere com o nanmean dos diários existentes
    diarios = sorted(f for f in os.listdir(dir_out)
                     if f.startswith("RF.OBS.2") and f.endswith("18.nc"))
    pilha = []
    for nome in diarios:
        with xr.open_dataset(os.path.join(dir_out, nome),
                             decode_times=False) as ds:
            v = ds[list(ds.data_vars)[0]].values[0]
        pilha.append(np.where(v <= -998, np.nan, v))
    # Acumulação em float64, como no rf_observado.agrega (o arredondamento
    # para 2 casas é sensível ao tipo quando a média cai exatamente em
    # 0,xx5 — o RF diário já vem com 2 decimais).
    esperado = np.round(np.nanmean(np.stack(pilha).astype(np.float64),
                                   axis=0), 2)
    with xr.open_dataset(media, decode_times=False) as ds:
        obtido = ds[list(ds.data_vars)[0]].values[0]
        obtido = np.where(obtido <= -998, np.nan, obtido)
        assert ds.attrs.get("agregacao") == "media"
        assert ds.attrs.get("dias_agregados") == str(len(diarios))
    assert np.allclose(esperado, obtido, equal_nan=True, atol=1e-6)

    with xr.open_dataset(serie) as ds:
        assert ds.sizes["time"] == len(diarios)
    print(f"Agregacoes (--media/--media-mensal/--mergetime) ok "
          f"({len(diarios)} dias)")


def teste_frequencia_percentil():
    """--frequencia e --percentil geram arquivos adicionais, conferidos
    contra o cálculo direto."""
    dir_out = f"{BASE}/data/output/2.2/RF_OBS_SEMVEG_SEMTOPO/netcdf"
    ini = (FIM - dt.timedelta(days=4)).strftime("%Y%m%d")
    cmd = [sys.executable, "rf_observado.py", "--base", BASE,
           "--de", ini, "--ate", FIM.strftime("%Y%m%d"),
           "--sem-vegetacao", "--sem-topografia", "--so-agrega",
           "--media", "--frequencia", "0.3", "--percentil", "90"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr

    periodo = f"{ini}-{FIM:%Y%m%d}"
    arq_freq = os.path.join(dir_out, f"RF.OBS.FREQ0.3.{periodo}.nc")
    arq_p90 = os.path.join(dir_out, f"RF.OBS.P90.{periodo}.nc")
    assert os.path.exists(arq_freq) and os.path.exists(arq_p90), \
        sorted(os.listdir(dir_out))

    diarios = sorted(f for f in os.listdir(dir_out)
                     if f.startswith("RF.OBS.2") and f.endswith("18.nc"))
    pilha = []
    for nome in diarios:
        with xr.open_dataset(os.path.join(dir_out, nome),
                             decode_times=False) as ds:
            v = ds[list(ds.data_vars)[0]].values[0]
        pilha.append(np.where(v <= -998, np.nan, v))
    P = np.stack(pilha)
    validos = np.sum(~np.isnan(P), axis=0)

    with xr.open_dataset(arq_freq, decode_times=False) as ds:
        assert set(ds.data_vars) == {"dias", "frequencia"}, list(ds.data_vars)
        assert ds.attrs["limiar"] == "0.3"
        dias = np.where(ds["dias"].values[0] <= -998, np.nan,
                        ds["dias"].values[0])
        pct = np.where(ds["frequencia"].values[0] <= -998, np.nan,
                       ds["frequencia"].values[0])
    esperado = np.where(validos > 0,
                        np.nansum(np.where(np.isnan(P), 0, P >= 0.3), axis=0),
                        np.nan)
    assert np.allclose(dias, esperado, equal_nan=True)
    assert np.allclose(pct, np.round(np.where(validos > 0,
                                              100.0 * esperado /
                                              np.maximum(validos, 1),
                                              np.nan), 1),
                       equal_nan=True, atol=0.06)

    with xr.open_dataset(arq_p90, decode_times=False) as ds:
        assert "percentil" in ds.attrs["agregacao"]
        obt = ds[list(ds.data_vars)[0]].values[0]
    obt = np.where(obt <= -998, np.nan, obt)
    esp = np.round(np.nanpercentile(P.astype(np.float64), 90, axis=0), 2)
    assert np.allclose(obt, esp, equal_nan=True, atol=1e-6)
    print(f"Frequencia (dias e %) e percentil 90 ok ({len(diarios)} dias)")


def teste_figura():
    """rf_figura.py gera PNG a partir dos NetCDF do RF."""
    dir_out = f"{BASE}/data/output/2.2/RF_OBS_SEMVEG_SEMTOPO/netcdf"
    ini = (FIM - dt.timedelta(days=4)).strftime("%Y%m%d")
    media = os.path.join(dir_out, f"RF.OBS.MEDIA.{ini}-{FIM:%Y%m%d}.nc")
    png = os.path.join(TMP, "figura.png")
    r = subprocess.run([sys.executable, "rf_figura.py", media,
                        "--saida", png], capture_output=True, text=True,
                       timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.exists(png) and os.path.getsize(png) > 10000

    # painel com todos os diários + paleta discreta
    painel = os.path.join(TMP, "painel.png")
    r = subprocess.run([sys.executable, "rf_figura.py",
                        os.path.join(dir_out, "RF.OBS.2*18.nc"),
                        "--painel", "--classes", "--colunas", "2",
                        "--saida", painel],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.exists(painel)

    # figuras das agregações de frequência e percentil
    freq = [f for f in os.listdir(dir_out) if ".FREQ" in f]
    perc = [f for f in os.listdir(dir_out) if re.search(r"\.P\d+\.", f)]
    assert freq and perc, (freq, perc)

    for extra, nome in (([], "freq_dias"),
                        (["--var", "frequencia"], "freq_pct")):
        alvo = os.path.join(TMP, nome + ".png")
        r = subprocess.run([sys.executable, "rf_figura.py",
                            os.path.join(dir_out, freq[0]), *extra,
                            "--saida", alvo],
                           capture_output=True, text=True, timeout=600)
        assert r.returncode == 0, r.stdout + r.stderr
        assert os.path.exists(alvo) and os.path.getsize(alvo) > 10000

    alvo = os.path.join(TMP, "percentil.png")
    r = subprocess.run([sys.executable, "rf_figura.py",
                        os.path.join(dir_out, perc[0]), "--saida", alvo],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.exists(alvo)

    # misturar frequência (contagem) com risco (0–1) na mesma figura é
    # recusado com mensagem clara — uma figura tem uma só barra de cores
    r = subprocess.run([sys.executable, "rf_figura.py",
                        os.path.join(dir_out, freq[0]),
                        os.path.join(dir_out, perc[0]),
                        "--painel", "--saida", os.path.join(TMP, "mix.png")],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode != 0, r.stdout
    assert "FREQU" in (r.stdout + r.stderr).upper()

    # escopo: --sem-periodo / --so-periodo separam o campo do período
    # inteiro (RF.OBS.MEDIA.AAAAMMDD-AAAAMMDD.nc) dos mensais/diários
    import rf_figura
    assert rf_figura.agrupamento_do_arquivo(
        "RF.OBS.MEDIA.20260727-20260731.nc") == "periodo"
    assert rf_figura.agrupamento_do_arquivo("RF.OBS.MEDIA.202607.nc") == "mensal"
    assert rf_figura.agrupamento_do_arquivo("RF.OBS.2026073118.nc") == "diario"

    curinga = os.path.join(dir_out, "RF.OBS.MEDIA.*.nc")
    todos = [f for f in os.listdir(dir_out) if f.startswith("RF.OBS.MEDIA.")]
    assert len(todos) >= 2, todos            # o do período + o(s) mensal(is)

    alvo = os.path.join(TMP, "so_periodo.png")
    r = subprocess.run([sys.executable, "rf_figura.py", curinga,
                        "--so-periodo", "--saida", alvo],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 de " in r.stdout, r.stdout
    assert os.path.exists(alvo)

    alvo = os.path.join(TMP, "sem_periodo.png")
    r = subprocess.run([sys.executable, "rf_figura.py", curinga, "--painel",
                        "--sem-periodo", "--saida", alvo],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"{len(todos) - 1} de {len(todos)}" in r.stdout, r.stdout
    assert os.path.exists(alvo)

    # escopo vazio -> erro explicativo
    r = subprocess.run([sys.executable, "rf_figura.py",
                        os.path.join(dir_out, "RF.OBS.MEDIA.202607.nc"),
                        "--so-periodo", "--saida", os.path.join(TMP, "x.png")],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode != 0 and "escopo" in (r.stdout + r.stderr)

    # --minimo-dias: descarta as agregações com poucos campos (os meses
    # incompletos das pontas do período)
    mensal = os.path.join(dir_out, f"RF.OBS.MEDIA.{FIM:%Y%m}.nc")
    n = rf_figura.dias_agregados(mensal)
    assert n == 4, n                       # o período de teste tem 4 dias
    assert rf_figura.dias_agregados(
        os.path.join(dir_out, f"RF.OBS.{FIM:%Y%m%d}18.nc")) is None

    alvo = os.path.join(TMP, "minimo.png")
    r = subprocess.run([sys.executable, "rf_figura.py", curinga, "--painel",
                        "--minimo-dias", "3", "--saida", alvo],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr      # 4 >= 3: nada some
    assert "Descartado" not in r.stdout, r.stdout

    r = subprocess.run([sys.executable, "rf_figura.py", curinga, "--painel",
                        "--minimo-dias", "5", "--saida", alvo],
                       capture_output=True, text=True, timeout=600)
    saida = r.stdout + r.stderr
    assert r.returncode != 0, saida        # todos têm 4 campos: sobra nada
    assert "Descartado" in saida and "MEDIA" in saida, saida

    cmap, _ = rf_figura.escala()
    assert rf_figura.CORES[0] == "#17b617" and rf_figura.CORES[-1] == "#a70000"
    print("rf_figura (mapa, painel, paleta do SLD, frequencia, percentil, "
          "escopo periodo/mensal e --minimo-dias) ok")


def teste_minimo_dias_agregacao():
    """--minimo-dias no rf_observado: o mês incompleto não é agregado."""
    dir_out = f"{BASE}/data/output/2.2/RF_OBS_SEMVEG_SEMTOPO/netcdf"
    mensal = os.path.join(dir_out, f"RF.OBS.MEDIA.{FIM:%Y%m}.nc")
    if os.path.exists(mensal):
        os.remove(mensal)

    cmd = [sys.executable, "rf_observado.py", "--base", BASE,
           "--de", (FIM - dt.timedelta(days=4)).strftime("%Y%m%d"),
           "--ate", FIM.strftime("%Y%m%d"),
           "--sem-vegetacao", "--sem-topografia", "--so-agrega",
           "--media-mensal", "--minimo-dias", "10"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    saida = r.stdout + r.stderr
    assert r.returncode == 0, saida
    assert "mês incompleto, não agregado" in saida, saida
    assert not os.path.exists(mensal), "o mês incompleto não deveria existir"

    # com o limiar abaixo do número de dias, volta a ser gerado
    cmd[-1] = "3"
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.exists(mensal), r.stdout
    print("--minimo-dias na agregacao (mes incompleto nao vira produto) ok")



if __name__ == "__main__":
    try:
        prepara_bancos()
        teste_periodos()
        teste_simular()
        teste_calculo()
        teste_agregacoes()
        teste_frequencia_percentil()
        teste_figura()
        teste_minimo_dias_agregacao()
        print()
        print("TODOS OS TESTES DO RF_OBSERVADO PASSARAM")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
