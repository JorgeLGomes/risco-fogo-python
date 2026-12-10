# -*- coding: utf-8 -*-
"""Testes das agregações (média, máximo, frequência e percentil).

Confere a EQUIVALÊNCIA das versões rápidas com as referências diretas do
numpy e com o caminho antigo (uma chamada por métrica), e mede o tempo —
o percentil era o gargalo dos produtos mensais/sazonais:

  1. percentil_por_ponto == np.nanpercentile (vários percentis, com
     valores ausentes e pontos sem nenhum dia válido);
  2. agrega_varias (uma passagem) == agrega_campos (uma passagem por
     métrica), arquivo a arquivo;
  3. o tamanho automático do bloco respeita o teto de memória;
  4. tempo de cada operação (informativo, impresso ao final).
"""

import datetime as dt
import os
import shutil
import tempfile
import time

import numpy as np
import xarray as xr

import rf_core

TMP = tempfile.mkdtemp(prefix="teste_agreg_")
NT, NLAT, NLON = 24, 120, 90


def prepara():
    """Campos diários sintéticos, com uma faixa sempre ausente."""
    rng = np.random.default_rng(3)
    lat = np.linspace(-40.0, 10.0, NLAT)
    lon = np.linspace(-75.0, -40.0, NLON)
    caminhos = []
    for k in range(NT):
        campo = np.clip(rng.random((NLAT, NLON)), 0, 1).round(2)
        campo[:15, :10] = np.nan                     # sempre ausente
        if k % 5 == 0:
            campo[20:25, :] = np.nan                 # ausente em alguns dias
        dia = dt.datetime(2026, 7, 1) + dt.timedelta(days=k)
        caminho = os.path.join(TMP, f"RF.OBS.{dia:%Y%m%d}18.nc")
        rf_core.grava_netcdf_rf(campo.astype(np.float32), lat, lon,
                                f"{dia:%Y%m%d}18", caminho)
        caminhos.append(caminho)
    return caminhos


def le(caminho, nome=None):
    with xr.open_dataset(caminho, decode_times=False) as ds:
        nome = nome or list(ds.data_vars)[0]
        v = ds[nome].values
        if v.ndim == 3:
            v = v[0]
        return np.where(v <= -998.0, np.nan, v), dict(ds.attrs)


def pilha_dos_arquivos(caminhos):
    return np.stack([le(c)[0] for c in caminhos])


# ---------------------------------------------------------------------------
# 1. Percentil rápido == np.nanpercentile
# ---------------------------------------------------------------------------

def teste_percentil_equivalente(caminhos):
    pilha = pilha_dos_arquivos(caminhos)
    for p in (5.0, 25.0, 50.0, 90.0, 99.0, 100.0, 0.0):
        with rf_core.sem_avisos_nan():
            esperado = np.nanpercentile(pilha.astype(np.float64), p, axis=0)
        obtido = rf_core.percentil_por_ponto(pilha, p)
        assert np.allclose(esperado, obtido, equal_nan=True, atol=1e-5), p
        assert np.array_equal(np.isnan(esperado), np.isnan(obtido)), p

    # ponto sem nenhum dia válido -> ausente, sem aviso
    todos_nan = np.full((5, 3, 3), np.nan, dtype=np.float32)
    assert np.all(np.isnan(rf_core.percentil_por_ponto(todos_nan, 90.0)))
    # um único dia válido -> o próprio valor, em qualquer percentil
    um_so = np.full((5, 2, 2), np.nan, dtype=np.float32)
    um_so[2] = 0.42
    assert np.allclose(rf_core.percentil_por_ponto(um_so, 10.0), 0.42)
    assert np.allclose(rf_core.percentil_por_ponto(um_so, 90.0), 0.42)
    print("1. percentil_por_ponto == np.nanpercentile (7 percentis) ok")


# ---------------------------------------------------------------------------
# 2. Uma passagem == uma chamada por métrica
# ---------------------------------------------------------------------------

def teste_uma_passagem(caminhos):
    quando = dt.datetime(2026, 7, 24, 18)
    ops = [("media", {}), ("maximo", {}),
           ("frequencia", {"limiar": 0.7}), ("percentil", {"percentil": 90.0})]

    t0 = time.time()
    separados = {}
    for operacao, extra in ops:
        saida = os.path.join(TMP, f"sep_{operacao}.nc")
        rf_core.agrega_campos(caminhos, saida, operacao, data_ref=quando,
                              log=lambda *a: None, **extra)
        separados[operacao] = saida
    t_sep = time.time() - t0

    t0 = time.time()
    pedidos = [(operacao, extra, os.path.join(TMP, f"jun_{operacao}.nc"), None)
               for operacao, extra in ops]
    resultado = rf_core.agrega_varias(caminhos, pedidos, data_ref=quando,
                                      log=lambda *a: None)
    t_jun = time.time() - t0

    assert len(resultado) == len(ops)
    for (operacao, _), (saida, usados) in zip(ops, resultado):
        assert usados == len(caminhos), (operacao, usados)
        with xr.open_dataset(saida, decode_times=False) as ds:
            variaveis = list(ds.data_vars)
        for nome in variaveis:
            a, attr_a = le(separados[operacao], nome)
            b, attr_b = le(saida, nome)
            assert np.allclose(a, b, equal_nan=True, atol=1e-6), \
                (operacao, nome, np.nanmax(np.abs(a - b)))
            assert np.array_equal(np.isnan(a), np.isnan(b)), (operacao, nome)
            assert attr_a.get("dias_agregados") == attr_b.get("dias_agregados")
            assert attr_a.get("limiar") == attr_b.get("limiar")

    # conferência independente das duas métricas de fluxo
    pilha = pilha_dos_arquivos(caminhos)
    with rf_core.sem_avisos_nan():
        media_ref = np.round(np.nanmean(pilha.astype(np.float64), axis=0), 2)
        dias_ref = np.where(np.sum(~np.isnan(pilha), axis=0) > 0,
                            np.sum(pilha >= 0.7, axis=0), np.nan)
    media, _ = le(os.path.join(TMP, "jun_media.nc"))
    dias, _ = le(os.path.join(TMP, "jun_frequencia.nc"), "dias")
    assert np.allclose(media_ref, media, equal_nan=True, atol=1e-6)
    assert np.allclose(dias_ref, dias, equal_nan=True)

    print(f"2. agrega_varias == agrega_campos, 4 metricas "
          f"({t_jun:.2f}s numa passagem contra {t_sep:.2f}s em quatro) ok")


# ---------------------------------------------------------------------------
# 3. Dimensionamento do bloco do percentil
# ---------------------------------------------------------------------------

def teste_blocos(caminhos):
    # o bloco cresce quando há poucos campos e encolhe quando há muitos
    poucos = rf_core.linhas_por_bloco(850, 30)
    muitos = rf_core.linhas_por_bloco(850, 396)
    assert poucos > muitos >= 8, (poucos, muitos)
    for n in (30, 396, 5000):
        linhas = rf_core.linhas_por_bloco(850, n)
        bytes_bloco = linhas * 850 * n * 4 * 2
        assert linhas >= 8
        assert bytes_bloco <= 32 * 1024 * 1024 or linhas == 8, (n, linhas)

    # o resultado não depende do tamanho do bloco
    quando = dt.datetime(2026, 7, 24, 18)
    referencia = None
    for linhas in (3, 17, NLAT):
        saida = os.path.join(TMP, f"p90_{linhas}.nc")
        rf_core.agrega_campos(caminhos, saida, "percentil", percentil=90.0,
                              data_ref=quando, log=lambda *a: None,
                              linhas_bloco=linhas)
        campo, _ = le(saida)
        if referencia is None:
            referencia = campo
        else:
            assert np.allclose(referencia, campo, equal_nan=True), linhas
    print("3. bloco do percentil: teto de memoria respeitado e resultado "
          "independente do tamanho ok")


def main():
    print(f"Área de teste: {TMP}\n")
    try:
        caminhos = prepara()
        teste_percentil_equivalente(caminhos)
        teste_uma_passagem(caminhos)
        teste_blocos(caminhos)
        print("\nTODOS OS TESTES DE AGREGACAO PASSARAM")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
