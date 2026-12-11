#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
focos_figura.py
===============

Figura independente dos FOCOS DE QUEIMADA detectados num período, a partir
do NetCDF gerado pelo focos_acumulados.py (não baixa nada de novo).

Os focos são somados em caixas de N graus (padrão: 1°) para que o mapa não
vire uma mancha preta na grade fina, e coloridos em escala log. A paleta
padrão é a mesma do Risco de Fogo (verde = poucos focos, vermelho =
muitos), e o tamanho da figura é o mesmo do rf_figura.py, para juntar
lado a lado com o junta_figuras.sh.

Exemplos:

    # focos de SON (já acumulados) em caixas de 1°, na mesma área e no
    # mesmo padrão da figura do RF
    python3 focos_figura.py focos_SON2026.nc \
        --referencia <obs>/RF.OBS.MEDIA.20260901-20261130.nc

    # caixas de 0,5°, só o Brasil, outro nome de saída
    python3 focos_figura.py focos_SON2026.nc --agregar 0.5 \\
        --dominio=-34,6,-75,-33 --saida focos_SON2026_br.png

    # pontos vazados (tamanho ~ nº de focos) em vez de caixas coloridas
    python3 focos_figura.py focos_SON2026.nc --modo pontos

    # junto com a previsão
    python3 rf_figura.py <besm>/RF.PREV.MEDIA.SON2026.nc --saida prev.png
    bash junta_figuras.sh -c 2 -o prev_e_focos.png prev.png \\
        focos_SON2026.png ...
"""

import argparse
import os
import re
import sys

import numpy as np

import rf_figura
from rf_figura import plt


def le_focos_nc(caminho, var):
    import xarray as xr
    with xr.open_dataset(caminho, decode_times=False) as ds:
        if var not in ds.data_vars:
            sys.exit(f"Erro: '{var}' não está em {caminho} "
                     f"(variáveis: {', '.join(ds.data_vars)}).")
        dados = np.asarray(ds[var].values, dtype=np.float64)
        if dados.ndim == 3:
            dados = dados[0]
        lat = np.asarray(ds["lat"].values, dtype=np.float64)
        lon = np.asarray(ds["lon"].values, dtype=np.float64)
        atributos = dict(ds.attrs)
    dados = np.where(np.isfinite(dados) & (dados > -998), dados, 0.0)
    if lat[0] > lat[-1]:
        lat, dados = lat[::-1], dados[::-1, :]
    return dados, lat, lon, atributos


def agrega(dados, lat, lon, caixa, dominio):
    """Soma em caixas de ``caixa`` graus dentro de ``dominio``
    (latS, latN, lonW, lonE). Devolve (soma, bordas_lat, bordas_lon)."""
    la_s, la_n, lo_w, lo_e = dominio
    bx = np.arange(lo_w, lo_e + caixa * 0.999, caixa)
    by = np.arange(la_s, la_n + caixa * 0.999, caixa)
    jj, ii = np.nonzero(dados > 0)
    soma, _, _ = np.histogram2d(lat[jj], lon[ii], bins=[by, bx],
                                weights=dados[jj, ii])
    return soma, by, bx


COR_OCEANO = "#eaf1f7"          # a mesma do rf_figura.py


def fundo_continente(ax, dominio, costa):
    """Como no rf_figura.py: oceano em azul-claro e continente em branco
    (onde não há foco). Precisa do pacote global-land-mask; sem ele, o
    fundo fica todo azul-claro."""
    la_s, la_n, lo_w, lo_e = dominio
    lat = np.arange(la_s, la_n + 0.05, 0.1)
    lon = np.arange(lo_w, lo_e + 0.05, 0.1)
    terra = rf_figura.mascara_oceano(np.ones((lat.size, lon.size)), lat, lon)
    if np.isfinite(terra).all():          # sem o pacote
        return
    from matplotlib.colors import ListedColormap
    ax.imshow(np.where(np.isfinite(terra), 1.0, np.nan), origin="lower",
              extent=[lo_w, lo_e, la_s, la_n], cmap=ListedColormap(["white"]),
              interpolation="nearest", aspect="auto", zorder=0)
    if costa:
        ax.contour(lon, lat, np.isfinite(terra).astype(float), levels=[0.5],
                   colors="0.45", linewidths=0.4, zorder=3)


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Figura dos focos detectados (saída do "
                    "focos_acumulados.py).")
    p.add_argument("focos", help="NetCDF do focos_acumulados.py.")
    p.add_argument("--var", default="focos", choices=("focos", "dias"),
                   help="nº de focos (padrão) ou nº de dias com foco.")
    p.add_argument("--agregar", type=float, default=1.0,
                   help="Tamanho das caixas em graus (padrão: 1; 0 = grade "
                        "do arquivo).")
    p.add_argument("--modo", default="caixas", choices=("caixas", "pontos"),
                   help="caixas coloridas (padrão) ou pontos vazados com "
                        "tamanho proporcional ao nº de focos.")
    p.add_argument("--escala", default="rf",
                   help="Paleta: rf (padrão, a do Risco de Fogo) ou um "
                        "colormap do matplotlib (ex.: YlOrRd, inferno_r).")
    p.add_argument("--min-focos", type=float, default=1,
                   help="Esconde caixas com menos de N (padrão: 1).")
    p.add_argument("--cor-pontos", default="black",
                   help="Cor dos pontos no modo pontos (padrão: black).")
    p.add_argument("--largura-pontos", type=float, default=0.5,
                   help="Contorno dos pontos no modo pontos (padrão: 0,5).")
    p.add_argument("--referencia", default=None,
                   help="NetCDF do RF (previsto ou observado) cuja área "
                        "será usada, para a figura casar com a do "
                        "rf_figura.py.")
    p.add_argument("--dominio", default=None,
                   help="latS,latN,lonW,lonE, com '=' (ex.: "
                        "--dominio=-34,6,-75,-33; padrão: a área do "
                        "arquivo).")
    p.add_argument("--costa", action="store_true",
                   help="Desenha a linha de costa (o rf_figura.py não "
                        "desenha).")
    p.add_argument("--titulo", default=None, help="Título (padrão: período, "
                   "satélite e total de focos).")
    p.add_argument("--saida", default=None,
                   help="PNG de saída (padrão: o nome do NetCDF com .png).")
    p.add_argument("--dpi", type=int, default=140)
    args = p.parse_args(argv)

    dados, lat, lon, at = le_focos_nc(args.focos, args.var)
    passo = float(np.median(np.abs(np.diff(lon)))) if lon.size > 1 else 0.25
    if args.dominio:
        try:
            dominio = tuple(float(x) for x in args.dominio.split(","))
            assert len(dominio) == 4
        except (ValueError, AssertionError):
            sys.exit(f"Erro: --dominio inválido: '{args.dominio}' "
                     "(use latS,latN,lonW,lonE).")
    elif args.referencia:
        _, lat_r, lon_r, _ = rf_figura.le_campo(args.referencia)
        dominio = (lat_r.min(), lat_r.max(), lon_r.min(), lon_r.max())
    else:                    # como o rf_figura.py: centros das bordas
        dominio = (lat.min(), lat.max(), lon.min(), lon.max())
    agregado = args.agregar > passo * 1.01
    caixa = args.agregar if agregado else passo
    soma, by, bx = agrega(dados, lat, lon, caixa, dominio)

    unidade = "focos" if args.var == "focos" else "dias com foco"
    rot_caixa = (f"caixa de {caixa:g}°".replace(".", ",") if agregado
                 else "célula")
    total = int(round(soma.sum())) if args.var == "focos" else None  # no domínio
    periodo = at.get("periodo", os.path.basename(args.focos))
    periodo = re.sub(r"(\d{4})-(\d{2})-(\d{2})", r"\3/\2/\1", periodo)
    sat = at.get("satelite", "")
    detalhe = [sat] if sat else []
    if total is not None:
        detalhe.append(f"{total:,} focos".replace(",", "."))
    titulo = args.titulo or (
        f"Focos detectados {periodo}"
        + (f" ({', '.join(detalhe)})" if detalhe else ""))

    fig, ax = plt.subplots(figsize=(7.2, 7.0))
    ax.set_facecolor(COR_OCEANO)
    fundo_continente(ax, dominio, args.costa)
    vmin = max(args.min_focos, 1.0)
    vmax = max(float(soma.max()), vmin * 2)
    cmap = rf_figura.escala()[0] if args.escala == "rf" else args.escala
    if args.modo == "caixas":
        from matplotlib.colors import LogNorm
        mostra = np.where(soma >= vmin, soma, np.nan)
        im = ax.pcolormesh(bx, by, mostra, cmap=cmap, shading="flat",
                           norm=LogNorm(vmin=vmin, vmax=vmax), zorder=1)
        cb = fig.colorbar(im, ax=ax, orientation="horizontal",
                          fraction=0.05, pad=0.10, aspect=40)
        marcas = [m * 10 ** k for k in range(7) for m in (1, 2, 5)
                  if vmin <= m * 10 ** k <= vmax]
        cb.set_ticks(marcas)
        cb.set_ticklabels([f"{m:,}".replace(",", ".") for m in marcas])
        cb.minorticks_off()
        cb.set_label(f"{unidade.capitalize()} por {rot_caixa} (escala log)",
                     fontsize=9, labelpad=26)   # = rf_figura (mesma altura)
        cb.ax.tick_params(labelsize=7)
        cb.outline.set_linewidth(0.5)
    else:
        cj, ci = np.nonzero(soma >= vmin)
        n = soma[cj, ci]
        x = (bx[:-1] + caixa / 2)[ci]
        y = (by[:-1] + caixa / 2)[cj]
        larg_pol = ax.get_position().width * fig.get_figwidth()
        dmax = float(np.clip(0.95 * larg_pol * 72 * caixa
                             / (dominio[3] - dominio[2]), 2.0, 30.0))

        def diametro(v):
            return dmax * (0.3 + 0.7 * np.log1p(v) / np.log1p(vmax))
        ordem = np.argsort(n)[::-1]
        ax.scatter(x[ordem], y[ordem], s=diametro(n[ordem]) ** 2,
                   facecolors="none", edgecolors=args.cor_pontos,
                   linewidths=args.largura_pontos, zorder=4)
        from matplotlib.lines import Line2D
        exemplos = sorted({vmin, float(np.round(np.sqrt(vmax))), vmax})
        ax.legend([Line2D([0], [0], marker="o", linestyle="",
                          markersize=diametro(e), markerfacecolor="none",
                          markeredgecolor=args.cor_pontos,
                          markeredgewidth=args.largura_pontos)
                   for e in exemplos], [f"{int(e)}" for e in exemplos],
                  title=f"{unidade.capitalize()} por {rot_caixa}",
                  loc="lower right", fontsize=7, title_fontsize=7,
                  framealpha=0.85, labelspacing=1.0, borderpad=0.8)
    ax.set_xlim(dominio[2], dominio[3])
    ax.set_ylim(dominio[0], dominio[1])
    ax.set_title(titulo, fontsize=10, pad=4)
    ax.set_xlabel("Longitude", fontsize=9)
    ax.set_ylabel("Latitude", fontsize=9)
    ax.tick_params(labelsize=7)
    ax.grid(True, color="0.85", linewidth=0.4, linestyle=":")

    saida = args.saida or os.path.splitext(args.focos)[0] + ".png"
    os.makedirs(os.path.dirname(os.path.abspath(saida)), exist_ok=True)
    fig.savefig(saida, dpi=args.dpi, bbox_inches="tight")
    plt.close(fig)
    print(f"Caixas com foco: {int((soma >= vmin).sum())}   máximo: "
          f"{int(soma.max())} {unidade} por {rot_caixa}")
    print(f"Figura: {saida}")


if __name__ == "__main__":
    main()
