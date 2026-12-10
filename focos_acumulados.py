#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
focos_acumulados.py
===================

Focos de queimadas REAIS acumulados num período (ex.: SON), em grade
regular, para comparar com o Risco de Fogo observado/previsto.

Fonte: dados abertos do Programa Queimadas/INPE (portal TerraBrasilis →
Dados para download → Focos de Queimadas), arquivos CSV MENSAIS da América
do Sul:

    https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/mensal/
        America_Sul/focos_mensal_AAAAMM.csv     (ou Brasil/)

Colunas: id, lat, lon, data_hora_gmt, satelite, municipio, estado, pais,
municipio_id, estado_id, pais_id, numero_dias_sem_chuva, precipitacao,
risco_fogo, bioma, frp. Os arquivos trazem TODOS os satélites (AQUA, TERRA,
NOAA-20/21, GOES-19, METOP...). Por padrão só entra o SATÉLITE DE
REFERÊNCIA (AQUA_M-T, passagem da tarde), que é o usado nas séries
históricas e estatísticas do INPE: a contagem com todos os satélites conta
o mesmo fogo várias vezes e muda com a constelação disponível.

Saída (NetCDF, na grade pedida):
    focos   nº de focos no período, por célula
    dias    nº de DIAS com pelo menos um foco, por célula

Exemplos:

    # SON 2026, satélite de referência, grade de 0,25° (baixa os CSV)
    python3 focos_acumulados.py --de 20260901 --ate 20261130

    # Mesma grade de um campo do RF (para comparar ponto a ponto)
    python3 focos_acumulados.py --de 20260901 --ate 20261130 \\
        --grade <saida>/RF.OBS.MEDIA.20260901-20261130.nc

    # Todos os satélites, CSV já baixados numa pasta, com figura
    python3 focos_acumulados.py --de 20260901 --ate 20261130 \\
        --satelite todos --dir-csv /dados/focos --figura

Requisitos: numpy, xarray, netCDF4 (matplotlib só com --figura).
"""

import argparse
import csv
import datetime as dt
import os
import sys
import urllib.request

import numpy as np

URL_MENSAL = ("https://dataserver-coids.inpe.br/queimadas/queimadas/focos/"
              "csv/mensal/{regiao}/focos_mensal_{ano}{mes:02d}.csv")
SATELITE_REFERENCIA = "AQUA_M-T"
DOMINIO_PADRAO = "-60.05,29.95,-114.95,-30.05"    # o mesmo do RF


# ---------------------------------------------------------------------------
# Arquivos
# ---------------------------------------------------------------------------

def meses_do_periodo(de, ate):
    """[(ano, mes)] que o período [de, ate] toca."""
    meses = []
    a, m = de.year, de.month
    while (a, m) <= (ate.year, ate.month):
        meses.append((a, m))
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    return meses


def arquivo_mensal(ano, mes, dir_csv, regiao="America_Sul", baixar=True,
                   log=print):
    """Caminho do CSV mensal no disco; baixa se não existir (e se permitido).

    O mês CORRENTE é sempre baixado de novo: o arquivo do mês em curso é
    atualizado todo dia no servidor."""
    nome = f"focos_mensal_{ano}{mes:02d}.csv"
    caminho = os.path.join(dir_csv, regiao, nome)
    hoje = dt.datetime.now(dt.timezone.utc)
    corrente = (ano, mes) == (hoje.year, hoje.month)
    if os.path.exists(caminho) and not corrente:
        return caminho
    if not baixar:
        if os.path.exists(caminho):
            return caminho
        raise FileNotFoundError(caminho)
    url = URL_MENSAL.format(regiao=regiao, ano=ano, mes=mes)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    log(f"Baixando {url}")
    temporario = caminho + ".parcial"
    req = urllib.request.Request(url, headers={
        "User-Agent": "focos_acumulados/1.0 (risco-fogo-python)"})
    with urllib.request.urlopen(req, timeout=300) as r, \
            open(temporario, "wb") as f:
        while True:
            bloco = r.read(1 << 20)
            if not bloco:
                break
            f.write(bloco)
    os.replace(temporario, caminho)
    return caminho


# ---------------------------------------------------------------------------
# Leitura e filtro
# ---------------------------------------------------------------------------

def le_focos(caminho, de, ate, satelites, dominio):
    """Lê um CSV de focos e devolve (lat, lon, dia[datetime64[D]]) dos focos
    dentro do período (datas inclusivas, em UTC), dos satélites pedidos
    (None = todos) e do domínio (latS, latN, lonW, lonE)."""
    lat_s, lat_n, lon_w, lon_e = dominio
    ini, fim = de.strftime("%Y-%m-%d"), ate.strftime("%Y-%m-%d")
    lats, lons, dias = [], [], []
    with open(caminho, newline="", encoding="utf-8", errors="replace") as f:
        leitor = csv.reader(f)
        cab = [c.strip().lower() for c in next(leitor)]
        try:
            i_lat, i_lon = cab.index("lat"), cab.index("lon")
            i_dt, i_sat = cab.index("data_hora_gmt"), cab.index("satelite")
        except ValueError as exc:
            raise RuntimeError(f"{caminho}: cabeçalho inesperado {cab}") \
                from exc
        for linha in leitor:
            if len(linha) <= max(i_lat, i_lon, i_dt, i_sat):
                continue
            dia = linha[i_dt][:10]
            if dia < ini or dia > fim:
                continue
            if satelites is not None and linha[i_sat].strip() not in satelites:
                continue
            try:
                la, lo = float(linha[i_lat]), float(linha[i_lon])
            except ValueError:
                continue
            if lat_s <= la <= lat_n and lon_w <= lo <= lon_e:
                lats.append(la)
                lons.append(lo)
                dias.append(dia)
    return (np.asarray(lats, dtype=np.float64),
            np.asarray(lons, dtype=np.float64),
            np.asarray(dias, dtype="datetime64[D]"))


# ---------------------------------------------------------------------------
# Grade
# ---------------------------------------------------------------------------

def bordas(centros):
    """Bordas das células a partir dos centros (crescentes)."""
    c = np.asarray(centros, dtype=np.float64)
    meio = (c[1:] + c[:-1]) / 2.0
    return np.concatenate([[c[0] - (meio[0] - c[0])], meio,
                           [c[-1] + (c[-1] - meio[-1])]])


def grade_regular(dominio, resolucao):
    lat_s, lat_n, lon_w, lon_e = dominio
    lat = np.arange(lat_s + resolucao / 2, lat_n, resolucao)
    lon = np.arange(lon_w + resolucao / 2, lon_e, resolucao)
    return lat, lon


def grade_de_arquivo(caminho):
    """Centros (lat, lon) crescentes da grade de um NetCDF do pipeline."""
    import xarray as xr
    with xr.open_dataset(caminho, decode_times=False) as ds:
        lat = np.asarray(ds["lat"].values, dtype=np.float64)
        lon = np.asarray(ds["lon"].values, dtype=np.float64)
    return np.sort(lat), np.sort(lon)


def acumula(lats, lons, dias, lat, lon):
    """Contagem de focos e de dias com foco por célula da grade."""
    b_lat, b_lon = bordas(lat), bordas(lon)
    focos, _, _ = np.histogram2d(lats, lons, bins=[b_lat, b_lon])
    # dias distintos com foco: um par (célula, dia) conta uma vez
    ila = np.searchsorted(b_lat, lats, side="right") - 1
    ilo = np.searchsorted(b_lon, lons, side="right") - 1
    ok = (ila >= 0) & (ila < lat.size) & (ilo >= 0) & (ilo < lon.size)
    celula = ila[ok].astype(np.int64) * lon.size + ilo[ok]
    pares = np.unique(np.stack([celula, dias[ok].astype(np.int64)]), axis=1)
    contagem_dias = np.bincount(pares[0], minlength=lat.size * lon.size)
    return (focos.astype(np.float32),
            contagem_dias.reshape(lat.size, lon.size).astype(np.float32))


# ---------------------------------------------------------------------------
# Saída
# ---------------------------------------------------------------------------

def grava(caminho, focos, dias, lat, lon, de, ate, satelite, n_total):
    import xarray as xr
    ds = xr.Dataset(
        {"focos": (("time", "lat", "lon"), focos[np.newaxis],
                   {"long_name": "Focos de queimadas acumulados no periodo",
                    "units": "focos"}),
         "dias": (("time", "lat", "lon"), dias[np.newaxis],
                  {"long_name": "Dias com pelo menos um foco no periodo",
                   "units": "dia"})},
        coords={"time": [ate],
                "lat": ("lat", lat, {"standard_name": "latitude",
                                     "units": "degrees_north"}),
                "lon": ("lon", lon, {"standard_name": "longitude",
                                     "units": "degrees_east"})},
        attrs={"title": f"Focos de queimadas {de:%Y%m%d}-{ate:%Y%m%d}",
               "fonte": "INPE/Programa Queimadas - dados abertos "
                        "(focos/csv/mensal)",
               "satelite": satelite,
               "periodo": f"{de:%Y-%m-%d} a {ate:%Y-%m-%d}",
               "focos_total": str(n_total),
               "dias_agregados": str((ate - de).days + 1),
               "history": f"gerado em {dt.datetime.now():%Y-%m-%d %H:%M} "
                          f"por focos_acumulados.py"})
    enc = {v: {"dtype": "float32", "zlib": True, "complevel": 4,
               "_FillValue": -999.0} for v in ("focos", "dias")}
    enc["time"] = {"units": "hours since 1900-01-01 00:00:00",
                   "calendar": "standard", "dtype": "float64"}
    os.makedirs(os.path.dirname(os.path.abspath(caminho)), exist_ok=True)
    ds.to_netcdf(caminho, format="NETCDF4_CLASSIC", encoding=enc)


def figura(caminho_png, focos, lat, lon, titulo):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LogNorm
    campo = np.where(focos > 0, focos, np.nan)
    fig, ax = plt.subplots(figsize=(7.2, 7.0))
    im = ax.imshow(campo, origin="lower", cmap="YlOrRd",
                   norm=LogNorm(vmin=1, vmax=max(2.0, np.nanmax(campo))),
                   extent=[lon.min(), lon.max(), lat.min(), lat.max()],
                   interpolation="nearest", aspect="auto")
    ax.set_title(titulo, fontsize=10)
    ax.set_xlabel("Longitude", fontsize=9)
    ax.set_ylabel("Latitude", fontsize=9)
    ax.grid(True, color="0.85", linewidth=0.4, linestyle=":")
    cb = fig.colorbar(im, ax=ax, orientation="horizontal", fraction=0.05,
                      pad=0.08, aspect=40)
    cb.set_label("Focos acumulados por célula (escala log)", fontsize=9)
    fig.savefig(caminho_png, dpi=140, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(
        description="Focos de queimadas reais acumulados num período "
                    "(dados abertos do INPE), em grade regular.")
    p.add_argument("--de", required=True, help="Primeiro dia AAAAMMDD.")
    p.add_argument("--ate", required=True, help="Último dia AAAAMMDD.")
    p.add_argument("--satelite", default=SATELITE_REFERENCIA,
                   help="Satélite(s), separados por vírgula, ou 'todos' "
                        f"(padrão: {SATELITE_REFERENCIA}, o de referência).")
    p.add_argument("--regiao", default="America_Sul",
                   choices=["America_Sul", "Brasil"],
                   help="Conjunto de arquivos do INPE (padrão: America_Sul).")
    p.add_argument("--dir-csv", default="data/input/focos",
                   help="Pasta dos CSV mensais (cache dos downloads).")
    p.add_argument("--sem-download", action="store_true",
                   help="Usa só os CSV já presentes em --dir-csv.")
    p.add_argument("--dominio", default=DOMINIO_PADRAO,
                   help=f"latS,latN,lonW,lonE (padrão: {DOMINIO_PADRAO}).")
    p.add_argument("--resolucao", type=float, default=0.25,
                   help="Tamanho da célula em graus (padrão: 0,25).")
    p.add_argument("--grade", default=None,
                   help="NetCDF cuja grade lat/lon será usada (ex.: um "
                        "RF.OBS.MEDIA...nc) — substitui --resolucao.")
    p.add_argument("--saida", default=None,
                   help="NetCDF de saída (padrão: "
                        "FOCOS.<satelite>.<de>-<ate>.nc na pasta atual).")
    p.add_argument("--figura", action="store_true",
                   help="Gera também um PNG ao lado do NetCDF.")
    args = p.parse_args()

    de = dt.datetime.strptime(args.de, "%Y%m%d")
    ate = dt.datetime.strptime(args.ate, "%Y%m%d")
    if ate < de:
        sys.exit("Erro: --ate anterior a --de.")
    dominio = tuple(float(x) for x in args.dominio.split(","))
    if args.satelite.lower() == "todos":
        satelites, rotulo_sat = None, "TODOS"
    else:
        satelites = {s.strip() for s in args.satelite.split(",") if s.strip()}
        rotulo_sat = "+".join(sorted(satelites))

    if args.grade:
        lat, lon = grade_de_arquivo(args.grade)
    else:
        lat, lon = grade_regular(dominio, args.resolucao)

    print(f"Período:  {de:%Y-%m-%d} a {ate:%Y-%m-%d}")
    print(f"Satélite: {rotulo_sat}")
    print(f"Grade:    {lat.size} x {lon.size} "
          + (f"(de {args.grade})" if args.grade else f"({args.resolucao}°)"))

    todas_la, todas_lo, todos_dias = [], [], []
    for ano, mes in meses_do_periodo(de, ate):
        try:
            caminho = arquivo_mensal(ano, mes, args.dir_csv, args.regiao,
                                     baixar=not args.sem_download)
        except Exception as exc:  # noqa: BLE001
            sys.exit(f"Erro: CSV de {ano}-{mes:02d} indisponível ({exc}).\n"
                     f"  Baixe-o do portal (Dados para download > Focos de "
                     f"Queimadas > Mensais) para "
                     f"{os.path.join(args.dir_csv, args.regiao)}/ e rode "
                     f"com --sem-download.")
        la, lo, di = le_focos(caminho, de, ate, satelites, dominio)
        print(f"  {ano}-{mes:02d}: {la.size} focos  ({caminho})")
        todas_la.append(la)
        todas_lo.append(lo)
        todos_dias.append(di)

    lats = np.concatenate(todas_la)
    lons = np.concatenate(todas_lo)
    dias = np.concatenate(todos_dias)
    if lats.size == 0:
        print("AVISO: nenhum foco no período/satélite/domínio pedidos — "
              "confira o nome do satélite (ex.: AQUA_M-T, NOAA-20).",
              file=sys.stderr)
    focos, dias_com_foco = acumula(lats, lons, dias, lat, lon)

    saida = args.saida or (f"FOCOS.{rotulo_sat}."
                           f"{de:%Y%m%d}-{ate:%Y%m%d}.nc")
    grava(saida, focos, dias_com_foco, lat, lon, de, ate, rotulo_sat,
          int(lats.size))
    print(f"Total: {lats.size} focos; {int((focos > 0).sum())} células com "
          f"foco -> {saida}")
    if args.figura:
        png = os.path.splitext(saida)[0] + ".png"
        figura(png, focos, lat, lon,
               f"Focos {rotulo_sat} — {de:%d/%m/%Y} a {ate:%d/%m/%Y} "
               f"({lats.size} focos)")
        print(f"Figura: {png}")


if __name__ == "__main__":
    main()
