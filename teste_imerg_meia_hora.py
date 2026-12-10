# -*- coding: utf-8 -*-
"""Teste do modo --local do prepara_imerg.py: diário a partir dos arquivos
de MEIA HORA do IMERG Early (3B-HHR-E...RT-H5), sem rede.

Os arquivos sintéticos imitam o HDF5 do IMERG: grupo Grid com lat, lon e
precipitation (time, lon, lat) em mm/h, _FillValue -9999.9 e dimensões
sem nome (phony_dim), como o netCDF4 enxerga o HDF5 da NASA.

1. Seleção dos arquivos do dia (um por meia hora; versão mais nova vence).
2. Dia completo: total = soma das taxas x 0,5 h; recorte e lat sul->norte.
3. Meias horas faltando: média x 24 h; abaixo do mínimo, o dia falha.
4. Ponta a ponta: arquivo no padrão do pipeline, lido pelo rf_core.
"""

import datetime as dt
import os
import shutil
import tempfile

import numpy as np

try:
    import h5py
except ImportError:
    h5py = None

import prepara_imerg as pi
import rf_config
import rf_core

if h5py is None:
    print("h5py nao instalado: teste do IMERG de meia hora PULADO")
    raise SystemExit(0)

DOMINIO = (-20.0, -10.0, -60.0, -50.0)
LAT = np.arange(-89.5, 90.0, 1.0)          # grade grossa (o real é 0,1°)
LON = np.arange(-179.5, 180.0, 1.0)
DIA = dt.datetime(2026, 12, 2)
raiz = tempfile.mkdtemp(prefix="imerg_hhr_")
pasta = os.path.join(raiz, "202612")
os.makedirs(pasta)


def grava_hhr(i, taxa, versao="V07C", dia=DIA):
    ini = dia + dt.timedelta(minutes=30 * i)
    fim = ini + dt.timedelta(minutes=29, seconds=59)
    nome = (f"3B-HHR-E.MS.MRG.3IMERG.{ini:%Y%m%d}-S{ini:%H%M%S}-"
            f"E{fim:%H%M%S}.{30 * i:04d}.{versao}.RT-H5")
    with h5py.File(os.path.join(pasta, nome), "w") as f:
        g = f.create_group("Grid")
        g["lat"] = LAT.astype(np.float32)
        g["lon"] = LON.astype(np.float32)
        d = g.create_dataset("precipitation",
                             data=taxa[np.newaxis].astype(np.float32))
        d.attrs["_FillValue"] = np.float32(-9999.9)
        d.attrs["units"] = "mm/hr"
    return nome


# taxa (lon, lat) em mm/h: valor = 1 + i/48 em todo lugar
taxas = []
for i in range(48):
    t = np.full((LON.size, LAT.size), 1.0 + i / 48.0, dtype=np.float32)
    t[0, 0] = -9999.9                      # sempre inválido (fora do domínio)
    taxas.append(t)
    grava_hhr(i, t)
# versão antiga da 1ª meia hora com valor absurdo: deve ser ignorada
grava_hhr(0, np.full((LON.size, LAT.size), 99.0), versao="V07B")
# arquivo de outro dia na mesma pasta: não pode entrar
grava_hhr(0, np.full((LON.size, LAT.size), 99.0), dia=DIA + dt.timedelta(1))

# 1 ----------------------------------------------------------------------
arqs = pi.arquivos_meia_hora(raiz, DIA)
assert len(arqs) == 48, len(arqs)
assert all(".V07C." in os.path.basename(a) for a in arqs)
assert "S000000" in arqs[0] and "S233000" in arqs[-1]
print("Teste 1 (arquivos do dia, versao mais nova) ok")

# 2 ----------------------------------------------------------------------
esperado = sum(1.0 + i / 48.0 for i in range(48)) * 0.5
prec, la, lo, n = pi.soma_meias_horas(arqs, DOMINIO)
assert n == 48 and la[0] < la[-1]
assert DOMINIO[0] <= la[0] and la[-1] <= DOMINIO[1]
assert DOMINIO[2] <= lo[0] and lo[-1] <= DOMINIO[3]
assert prec.shape == (la.size, lo.size)
assert np.allclose(prec, esperado, rtol=1e-5), (prec.mean(), esperado)
print(f"Teste 2 (dia completo = {esperado:.2f} mm, recorte) ok")

# 3 ----------------------------------------------------------------------
prec44, *_ = pi.soma_meias_horas(arqs[:44], DOMINIO)
media = np.mean([1.0 + i / 48.0 for i in range(44)]) * 24.0
assert np.allclose(prec44, media, rtol=1e-5)
try:
    pi.soma_meias_horas(arqs[:40], DOMINIO, minimo=44)
    raise AssertionError("deveria falhar abaixo do minimo")
except RuntimeError:
    pass
print("Teste 3 (meias horas faltando: media x 24; minimo) ok")

# 4 ----------------------------------------------------------------------
caminhos = rf_config.padrao()["caminhos"]
erros = pi.processa_local([DIA, DIA + dt.timedelta(2)], raiz, "{ano}{mes}",
                          44, DOMINIO, raiz, caminhos, False)
assert len(erros) == 1 and erros[0][0] == DIA + dt.timedelta(2)  # sem arquivos
destino = rf_config.caminho_imerg(raiz, caminhos, DIA)
dados, la2, lo2 = rf_core.le_precip_arquivo(destino, "prec")
assert dados.shape == (1, la.size, lo.size)
assert np.allclose(dados[0], esperado, rtol=1e-5)
print("Teste 4 (arquivo no padrao do pipeline, lido pelo rf_core) ok")

shutil.rmtree(raiz)
print("\nTODOS OS TESTES DO IMERG DE MEIA HORA PASSARAM")
