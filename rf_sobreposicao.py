#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rf_sobreposicao.py
==================

Sobrepõe o Risco de Fogo OBSERVADO ao PREVISTO numa mesma figura:

  - o PREVISTO é desenhado em cores, na paleta oficial (a mesma do
    rf_figura.py);
  - o OBSERVADO entra como LINHAS DE CONTORNO nos limiares das classes
    (0,40 Baixo/Médio, 0,70 Médio/Alto e 0,95 Alto/Crítico, por padrão).

Assim, onde a linha preta de 0,70 do observado coincide com a transição
para o laranja do previsto, a previsão acertou a posição da área de risco
alto; onde não coincide, dá para ver se a previsão errou para mais ou para
menos.

Com --diferenca, acrescenta um segundo painel com OBSERVADO − PREVISTO
(vermelho = observado maior que o previsto, ou seja, previsão subestimou).

As grades podem ser diferentes: o observado é interpolado (bilinear) para
a grade do previsto. Os arquivos podem ser diários ou agregados (médias,
percentis...).

Exemplos:

    # Média de SON: BESM (previsto) x IMERG+ERA5 (observado)
    python3 rf_sobreposicao.py \\
        --previsto  <besm>/RF.PREV.MEDIA.SON2026.nc \\
        --observado <obs>/RF.OBS.MEDIA.20260901-20261130.nc \\
        --diferenca --saida son2026_prev_x_obs.png

    # Outros limiares de contorno
    python3 rf_sobreposicao.py --previsto P.nc --observado O.nc \\
        --contornos 0.5,0.7,0.9
"""

import argparse
import os
import sys

import numpy as np

import rf_core
import rf_figura
from rf_figura import plt


def le(caminho, nome_var=None):
    dados, lat, lon, atributos = rf_figura.le_campo(caminho, nome_var)
    if lat[0] > lat[-1]:
        lat, dados = lat[::-1], dados[::-1, :]
    return dados, lat, lon, atributos


def para_grade(dados, lat, lon, lat_ref, lon_ref):
    """Interpola para a grade de referência quando as grades diferem."""
    if (lat.size == lat_ref.size and lon.size == lon_ref.size
            and np.allclose(lat, lat_ref) and np.allclose(lon, lon_ref)):
        return dados
    return rf_core.interp_bilinear(dados, lat, lon, lat_ref, lon_ref)


def media_em_blocos(dados, lat, lon, graus):
    """Média em blocos de ~``graus`` (ignora NaN) para desenhar contornos
    legíveis: na grade de 1 km, as linhas do campo bruto viram ruído."""
    passo = float(np.median(np.abs(np.diff(lat)))) if lat.size > 1 else 0
    k = int(round(graus / passo)) if (graus and passo) else 1
    if k <= 1:
        return dados, lat, lon
    ny, nx = (dados.shape[0] // k) * k, (dados.shape[1] // k) * k
    blocos = dados[:ny, :nx].reshape(ny // k, k, nx // k, k)
    with rf_core.sem_avisos_nan():
        media = np.nanmean(blocos, axis=(1, 3))
    return (media, lat[:ny].reshape(-1, k).mean(axis=1),
            lon[:nx].reshape(-1, k).mean(axis=1))


def titulo_de(caminho, atributos, ci_texto):
    rot = rf_figura.rotulo_do_arquivo(caminho, atributos)
    return rot + (f" — {ci_texto}" if ci_texto else "")


def main():
    p = argparse.ArgumentParser(
        description="Sobrepõe o RF observado (contornos) ao previsto "
                    "(cores).")
    p.add_argument("--previsto", required=True,
                   help="NetCDF do RF previsto (campo em cores).")
    p.add_argument("--observado", required=True,
                   help="NetCDF do RF observado (linhas de contorno).")
    p.add_argument("--contornos", default="0.4,0.7,0.95",
                   help="Limiares das linhas do observado (padrão: "
                        "0.4,0.7,0.95 — limites das classes).")
    p.add_argument("--suavizar", type=float, default=0.25,
                   help="Contornos do observado sobre a média em blocos de "
                        "N graus (padrão: 0,25; 0 = campo bruto). Na grade "
                        "de 1 km, sem isso as linhas viram ruído.")
    p.add_argument("--escala-linhas", default="cool",
                   help="Colormap do matplotlib para as linhas do observado "
                        "(padrão: cool, ciano->magenta, que contrasta com o "
                        "verde-amarelo-vermelho do previsto; ex.: Blues, "
                        "Purples, plasma).")
    p.add_argument("--cores-linhas", default=None,
                   help="Cores explícitas, uma por limiar, separadas por "
                        "vírgula (ex.: 'cyan,blue,black' ou '#00bfff,"
                        "#1f3fff,#4b0082'). Substitui --escala-linhas.")
    p.add_argument("--largura-linhas", type=float, default=1.4,
                   help="Espessura das linhas (padrão: 1,4; ex.: 0.6 "
                        "para linhas finas).")
    p.add_argument("--estilo-linhas", default="continua",
                   help="Tipo de linha: continua, tracejada, pontilhada ou "
                        "traco-ponto. Um só vale para todos os limiares; "
                        "uma lista separada por vírgula dá um estilo por "
                        "limiar (ex.: pontilhada,continua,tracejada).")
    p.add_argument("--sem-halo", action="store_true",
                   help="Tira o contorno branco das linhas (fica melhor "
                        "com linhas bem finas).")
    p.add_argument("--diferenca", action="store_true",
                   help="Acrescenta o painel OBSERVADO − PREVISTO.")
    p.add_argument("--classes", action="store_true",
                   help="Previsto em faixas discretas em vez da rampa.")
    p.add_argument("--sem-mascara", action="store_true",
                   help="Não aplica a máscara de oceano.")
    p.add_argument("--titulo", default=None, help="Título geral.")
    p.add_argument("--saida", default="rf_previsto_x_observado.png",
                   help="PNG de saída.")
    p.add_argument("--dpi", type=int, default=140)
    args = p.parse_args()

    try:
        niveis = sorted(float(x) for x in args.contornos.split(",") if x)
    except ValueError:
        sys.exit(f"Erro: --contornos inválido: '{args.contornos}'.")

    prev, lat, lon, at_prev = le(args.previsto)
    obs, lat_o, lon_o, at_obs = le(args.observado)
    obs = para_grade(obs, lat_o, lon_o, lat, lon)
    if not args.sem_mascara:
        prev = rf_figura.mascara_oceano(prev, lat, lon)
        obs = rf_figura.mascara_oceano(obs, lat, lon)
    # só compara onde os dois existem
    comum = np.isfinite(prev) & np.isfinite(obs)
    obs_c = np.where(comum, obs, np.nan)

    ci = rf_figura.condicao_inicial(args.previsto, at_prev)
    ci_texto = rf_figura.texto_ci(ci) if ci else ""
    tit_prev = titulo_de(args.previsto, at_prev, ci_texto)
    tit_obs = rf_figura.rotulo_do_arquivo(args.observado, at_obs)

    n_paineis = 2 if args.diferenca else 1
    fig, eixos = plt.subplots(1, n_paineis, figsize=(7.4 * n_paineis, 7.6),
                              squeeze=False)
    ax = eixos[0][0]
    cmap, norm = rf_figura.escala(discreta=args.classes)
    extensao = [lon.min(), lon.max(), lat.min(), lat.max()]
    im = ax.imshow(prev, origin="lower", extent=extensao, cmap=cmap,
                   norm=norm, interpolation="nearest", aspect="auto")
    obs_l, lat_l, lon_l = media_em_blocos(obs_c, lat, lon, args.suavizar)
    if args.cores_linhas:
        cores = [c.strip() for c in args.cores_linhas.split(",") if c.strip()]
        if len(cores) < len(niveis):
            sys.exit(f"Erro: --cores-linhas tem {len(cores)} cor(es) para "
                     f"{len(niveis)} limiar(es).")
    else:
        # Escala própria das linhas, fora das cores do previsto (verde-
        # amarelo-vermelho): azul claro -> azul -> roxo escuro.
        from matplotlib import colormaps
        escala_l = colormaps[args.escala_linhas]
        pos = np.linspace(0.35, 1.0, len(niveis)) if len(niveis) > 1 \
            else [0.8]
        cores = [escala_l(x) for x in pos]
    nomes_estilo = {"continua": "solid", "contínua": "solid",
                    "solid": "solid", "tracejada": "dashed",
                    "dashed": "dashed", "pontilhada": "dotted",
                    "dotted": "dotted", "traco-ponto": "dashdot",
                    "traço-ponto": "dashdot", "dashdot": "dashdot"}
    pedidos = [e.strip().lower() for e in args.estilo_linhas.split(",")
               if e.strip()]
    invalidos = [e for e in pedidos if e not in nomes_estilo]
    if invalidos or not pedidos:
        sys.exit(f"Erro: --estilo-linhas inválido: {invalidos or ['(vazio)']}"
                 f". Use continua, tracejada, pontilhada ou traco-ponto.")
    if len(pedidos) == 1:
        pedidos = pedidos * len(niveis)
    elif len(pedidos) < len(niveis):
        sys.exit(f"Erro: --estilo-linhas tem {len(pedidos)} estilo(s) para "
                 f"{len(niveis)} limiar(es).")
    estilos = [nomes_estilo[e] for e in pedidos[:len(niveis)]]

    from matplotlib import patheffects
    halo = [] if args.sem_halo else [
        patheffects.Stroke(linewidth=args.largura_linhas * 2 + 0.8,
                           foreground="white"), patheffects.Normal()]
    cs = ax.contour(lon_l, lat_l, obs_l, levels=niveis,
                    colors=cores[:len(niveis)],
                    linewidths=args.largura_linhas, linestyles=estilos)
    if halo:
        cs.set_path_effects(halo)
    rotulos = ax.clabel(cs, fmt=lambda v: f"{v:.2f}".replace(".", ","),
                        fontsize=7)
    for r in rotulos:
        r.set_path_effects([patheffects.withStroke(linewidth=2,
                                                   foreground="white")])
    from matplotlib.lines import Line2D
    ax.legend([Line2D([0], [0], color=c, lw=args.largura_linhas + 0.5,
                      linestyle=e, path_effects=halo)
               for c, e in zip(cores[:len(niveis)], estilos)],
              [f"Obs. {v:.2f}".replace(".", ",") for v in niveis],
              title="RF observado", loc="lower left", fontsize=7,
              title_fontsize=7, framealpha=0.85)
    ax.set_title(f"Previsto (cores): {tit_prev}\n"
                 f"Observado (linhas): {tit_obs}", fontsize=9)
    ax.set_xlabel("Longitude", fontsize=9)
    ax.set_ylabel("Latitude", fontsize=9)
    ax.tick_params(labelsize=7)
    ax.grid(True, color="0.85", linewidth=0.4, linestyle=":")
    cb = fig.colorbar(im, ax=ax, orientation="horizontal", fraction=0.05,
                      pad=0.08, aspect=40, ticks=rf_figura.QUANTIDADES)
    cb.ax.set_xticklabels([f"{q:.2f}".replace(".", ",")
                           for q in rf_figura.QUANTIDADES], fontsize=7)
    cb.set_label("Risco de Fogo previsto  •  linhas: RF observado = "
                 + ", ".join(f"{v:.2f}".replace(".", ",") for v in niveis),
                 fontsize=8)

    dif = obs_c - np.where(comum, prev, np.nan)
    if args.diferenca:
        ax2 = eixos[0][1]
        lim = 0.5
        im2 = ax2.imshow(dif, origin="lower", extent=extensao, cmap="RdBu_r",
                         vmin=-lim, vmax=lim, interpolation="nearest",
                         aspect="auto")
        vies = float(np.nanmean(dif)) if np.isfinite(dif).any() else np.nan
        ax2.set_title(f"Observado − Previsto\n(viés médio {vies:+.3f})"
                      .replace(".", ","), fontsize=9)
        ax2.set_xlabel("Longitude", fontsize=9)
        ax2.tick_params(labelsize=7)
        ax2.grid(True, color="0.85", linewidth=0.4, linestyle=":")
        cb2 = fig.colorbar(im2, ax=ax2, orientation="horizontal",
                           fraction=0.05, pad=0.08, aspect=40,
                           extend="both")
        cb2.set_label("Vermelho: previsão subestimou  •  azul: "
                      "superestimou", fontsize=8)

    if args.titulo:
        fig.suptitle(args.titulo, fontsize=12)

    # Estatísticas simples nos pontos comuns
    if comum.any():
        p_ = prev[comum]
        o_ = obs[comum]
        corr = float(np.corrcoef(p_, o_)[0, 1]) if p_.size > 1 else np.nan
        rmse = float(np.sqrt(np.mean((o_ - p_) ** 2)))
        acerto = {v: float(np.mean((p_ >= v) == (o_ >= v))) for v in niveis}
        print(f"Pontos comparados: {comum.sum()}")
        print(f"Viés (obs − prev): {float(np.mean(o_ - p_)):+.3f}   "
              f"RMSE: {rmse:.3f}   correlação: {corr:.3f}")
        for v, a in acerto.items():
            print(f"Concordância acima/abaixo de {v:.2f}: {100 * a:.1f}%")
    else:
        print("AVISO: nenhum ponto em comum entre previsto e observado.",
              file=sys.stderr)

    os.makedirs(os.path.dirname(os.path.abspath(args.saida)), exist_ok=True)
    fig.savefig(args.saida, dpi=args.dpi, bbox_inches="tight")
    plt.close(fig)
    print(f"Figura: {args.saida}")


if __name__ == "__main__":
    main()
