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

Com --focos, sobrepõe também os FOCOS DE QUEIMADA realmente detectados
(NetCDF gerado pelo focos_acumulados.py): cada célula com foco vira um
ponto, de tamanho proporcional ao número de focos, e o script informa que
fração dos focos caiu em cada classe do RF previsto. --focos pode ser
usado sozinho (sem --observado) ou junto com as linhas do RF observado.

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

    # Focos detectados (AQUA_M-T) em SON sobre o RF previsto
    python3 focos_acumulados.py --de 20260901 --ate 20261130 \\
        --grade <besm>/RF.PREV.MEDIA.SON2026.nc --saida focos_SON2026.nc
    python3 rf_sobreposicao.py --previsto <besm>/RF.PREV.MEDIA.SON2026.nc \\
        --focos focos_SON2026.nc --saida son2026_prev_x_focos.png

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


def desenha_focos(ax, args, prev, lat, lon, ax_painel=None):
    """Pontos nas células com foco (tamanho ~ log do nº de focos) e a
    fração dos focos em cada classe do RF previsto. Devolve a linha de
    título."""
    focos, lat_f, lon_f, at_f = le(args.focos, args.var_focos)
    focos = np.where(np.isfinite(focos), focos, 0.0)
    jj, ii = np.nonzero(focos > 0)
    n = focos[jj, ii]
    unidade = "focos" if at_f.get("_variavel") == "focos" else "dias c/ foco"
    periodo = at_f.get("periodo") or os.path.basename(args.focos)
    import re
    periodo = re.sub(r"(\d{4})-(\d{2})-(\d{2})", r"\3/\2/\1", periodo)
    sat = at_f.get("satelite", "")
    texto = (f"Focos detectados (pontos): {periodo}" if ax_painel is None
             else f"Focos detectados: {periodo}") + \
        (f" — {sat}" if sat else "")
    if n.size == 0:
        print("AVISO: nenhuma célula com foco no arquivo/limiar dado.",
              file=sys.stderr)
        return texto + " — nenhum foco"
    # --- desenho: soma em caixas de --agregar-focos graus ---------------
    passo_f = float(np.median(np.abs(np.diff(lon_f)))) if lon_f.size > 1 \
        else 0.25
    agregado = args.agregar_focos > passo_f * 1.01
    caixa = args.agregar_focos if agregado else passo_f
    # caixas alinhadas à borda do domínio do previsto
    x0 = lon.min() - (lon[1] - lon[0]) / 2 if lon.size > 1 else lon.min()
    y0 = lat.min() - (lat[1] - lat[0]) / 2 if lat.size > 1 else lat.min()
    x1 = lon.max() + (x0 - lon.min()) * -1
    y1 = lat.max() + (y0 - lat.min()) * -1
    bx = np.arange(x0, x1 + caixa * 0.999, caixa)
    by = np.arange(y0, y1 + caixa * 0.999, caixa)
    soma, _, _ = np.histogram2d(lat_f[jj], lon_f[ii], bins=[by, bx],
                                weights=n)
    rotulo_caixa = (f"caixa de {caixa:g}°".replace(".", ",") if agregado
                    else "célula")

    if ax_painel is not None:
        # Painel próprio: nº de focos por caixa, mesma área do previsto
        from matplotlib.colors import LogNorm
        mostra = np.where(soma >= max(args.min_focos, 1), soma, np.nan)
        vmax = float(np.nanmax(mostra)) if np.isfinite(mostra).any() else 1
        cmap_f = (rf_figura.escala()[0] if args.escala_focos == "rf"
                  else args.escala_focos)
        im = ax_painel.pcolormesh(bx, by, mostra, cmap=cmap_f,
                                  norm=LogNorm(vmin=max(args.min_focos, 1),
                                               vmax=max(vmax, 2)),
                                  shading="flat")
        cb = ax_painel.figure.colorbar(im, ax=ax_painel,
                                       orientation="horizontal",
                                       fraction=0.05, pad=0.08, aspect=40)
        cb.set_label(f"{unidade.capitalize()} por {rotulo_caixa} "
                     "(escala log)", fontsize=8)
        cb.ax.tick_params(labelsize=7)
        ax_painel.set_xlim(lon.min(), lon.max())
        ax_painel.set_ylim(lat.min(), lat.max())
    else:
        cj, ci = np.nonzero(soma >= max(args.min_focos, 1e-9))
        n_d = soma[cj, ci]
        y_d = (by[:-1] + caixa / 2)[cj]
        x_d = (bx[:-1] + caixa / 2)[ci]
        if n_d.size == 0:
            print("AVISO: nenhuma caixa atinge --min-focos.", file=sys.stderr)
            n_d = np.array([1.0])
            x_d = y_d = np.array([np.nan])
        nmax = float(n_d.max())
        if args.tamanho_focos:
            dmax = args.tamanho_focos
        else:                     # o tamanho da caixa no mapa, em pontos
            larg_pol = ax.get_position().width * ax.figure.get_figwidth()
            dmax = 0.95 * larg_pol * 72 * caixa / float(np.ptp(lon) or 1)
            dmax = float(np.clip(dmax, 2.0, 30.0))

        def diametro(v):
            if nmax <= 1:
                return dmax * 0.6
            return dmax * (0.3 + 0.7 * np.log1p(v) / np.log1p(nmax))
        ordem = np.argsort(n_d)[::-1]      # menores por cima das maiores
        marcador = "s" if args.marcador_focos == "quadrado" else "o"
        preench = args.cor_focos if args.focos_preenchidos else "none"
        ax.scatter(x_d[ordem], y_d[ordem], s=diametro(n_d[ordem]) ** 2,
                   marker=marcador, facecolors=preench,
                   edgecolors=args.cor_focos, linewidths=args.largura_focos,
                   alpha=0.85, zorder=4)
        ax.set_xlim(lon.min(), lon.max())
        ax.set_ylim(lat.min(), lat.max())
        # legenda de tamanhos
        from matplotlib.lines import Line2D
        exemplos = sorted({max(1.0, float(args.min_focos)),
                           float(np.round(np.sqrt(nmax))), nmax})
        exemplos = ([e for e in exemplos if args.min_focos <= e <= nmax]
                    or [nmax])
        alcas = [Line2D([0], [0], marker=marcador, linestyle="",
                        markersize=diametro(e), markerfacecolor=preench,
                        markeredgecolor=args.cor_focos,
                        markeredgewidth=args.largura_focos, alpha=0.85)
                 for e in exemplos]
        ax.add_artist(ax.legend(alcas, [f"{int(e)}" for e in exemplos],
                                title=f"{unidade.capitalize()} por "
                                      + rotulo_caixa,
                                loc="lower right", fontsize=7,
                                title_fontsize=7, framealpha=0.85,
                                labelspacing=1.0, borderpad=0.8))

    # Em que classe do previsto caíram os focos (célula mais próxima)
    def mais_proximo(centros, x):
        k = np.clip(np.searchsorted(centros, x), 1, centros.size - 1)
        return np.where(np.abs(x - centros[k - 1]) <= np.abs(x - centros[k]),
                        k - 1, k)
    la, lo = lat_f[jj], lon_f[ii]
    meio_y = float(np.median(np.abs(np.diff(lat)))) / 2 if lat.size > 1 else 0
    meio_x = float(np.median(np.abs(np.diff(lon)))) / 2 if lon.size > 1 else 0
    dentro = ((la >= lat.min() - meio_y) & (la <= lat.max() + meio_y)
              & (lo >= lon.min() - meio_x) & (lo <= lon.max() + meio_x))
    rf_nos_focos = np.full(n.shape, np.nan, dtype=np.float32)
    rf_nos_focos[dentro] = prev[mais_proximo(lat, la[dentro]),
                                mais_proximo(lon, lo[dentro])]
    valido = np.isfinite(rf_nos_focos)
    total = float(n[valido].sum())
    if total == 0:
        print("AVISO: nenhum foco cai em ponto válido do previsto.",
              file=sys.stderr)
        return texto
    limites = [0.0] + list(rf_figura.QUANTIDADES)
    area = np.isfinite(prev)
    print(f"{unidade.capitalize()} considerados: {int(total)} "
          f"({int(n[~valido].sum())} fora da área válida do previsto)")
    print(f"{'Classe prevista':<16}{'% dos ' + unidade:>18}{'% da área':>12}")
    for k, (nome, a, b) in enumerate(zip(rf_figura.NOMES, limites[:-1],
                                         limites[1:])):
        ultimo = k == len(rf_figura.NOMES) - 1
        sel = valido & (rf_nos_focos >= a) & (
            (rf_nos_focos <= b) if ultimo else (rf_nos_focos < b))
        na_area = (prev >= a) & ((prev <= b) if ultimo else (prev < b))
        print(f"{nome:<16}{100 * n[sel].sum() / total:>17.1f}%"
              f"{100 * np.mean(na_area[area]):>11.1f}%")
    pct_alto = 100 * n[valido & (rf_nos_focos >= 0.70)].sum() / total
    return texto + f" — {pct_alto:.0f}% em RF previsto ≥ 0,70"


def titulo_de(caminho, atributos, ci_texto):
    rot = rf_figura.rotulo_do_arquivo(caminho, atributos)
    return rot + (f" — {ci_texto}" if ci_texto else "")


def main():
    p = argparse.ArgumentParser(
        description="Sobrepõe o RF observado (contornos) e/ou os focos "
                    "detectados (pontos) ao RF previsto (cores).")
    p.add_argument("--previsto", required=True,
                   help="NetCDF do RF previsto (campo em cores).")
    p.add_argument("--observado", default=None,
                   help="NetCDF do RF observado (linhas de contorno).")
    p.add_argument("--focos", default=None,
                   help="NetCDF de focos detectados (saída do "
                        "focos_acumulados.py), desenhados como pontos.")
    p.add_argument("--var-focos", default="focos", choices=("focos", "dias"),
                   help="Variável dos focos: nº de focos (padrão) ou nº de "
                        "dias com foco por célula.")
    p.add_argument("--min-focos", type=float, default=1,
                   help="Só desenha células com pelo menos N (padrão: 1).")
    p.add_argument("--cor-focos", default="black",
                   help="Cor dos pontos de foco (padrão: black).")
    p.add_argument("--agregar-focos", type=float, default=1.0,
                   help="Para o DESENHO, soma os focos em caixas de N graus "
                        "(padrão: 1; 0 = grade do arquivo). Na grade fina "
                        "os pontos se sobrepõem e o mapa fica preto. As "
                        "estatísticas usam sempre a grade original.")
    p.add_argument("--tamanho-focos", type=float, default=None,
                   help="Diâmetro máximo dos marcadores, em pontos "
                        "tipográficos (padrão: o tamanho da caixa de "
                        "agregação no mapa).")
    p.add_argument("--focos-em-painel", action="store_true",
                   help="Em vez de pontos sobre o previsto, desenha os focos "
                        "num painel ao lado, na mesma área e escala de "
                        "caixas (mais fácil de comparar com o previsto).")
    p.add_argument("--escala-focos", default="rf",
                   help="Paleta do painel de focos: rf (padrão, a mesma do "
                        "previsto: verde = poucos focos, vermelho = muitos) "
                        "ou um colormap do matplotlib (ex.: YlGnBu).")
    p.add_argument("--observado-em-painel", action="store_true",
                   help="Desenha também o RF observado num painel próprio, "
                        "na mesma paleta e escala do previsto.")
    p.add_argument("--marcador-focos", default="circulo",
                   choices=("circulo", "quadrado"),
                   help="Forma dos marcadores de foco (padrão: circulo; "
                        "quadrado lembra a célula da grade).")
    p.add_argument("--largura-focos", type=float, default=0.5,
                   help="Espessura do contorno dos marcadores (padrão: 0,5).")
    p.add_argument("--focos-preenchidos", action="store_true",
                   help="Preenche os marcadores (padrão: vazados, só o "
                        "contorno).")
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
                        "Purples, plasma; rf = a paleta do previsto, cada "
                        "linha na cor do seu valor de RF).")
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
    p.add_argument("--sem-costa", action="store_true",
                   help="Não desenha a linha continente/oceano.")
    p.add_argument("--titulo", default=None, help="Título geral.")
    p.add_argument("--saida", default="rf_previsto_x_observado.png",
                   help="PNG de saída.")
    p.add_argument("--dpi", type=int, default=140)
    args = p.parse_args()
    if not args.observado and not args.focos:
        sys.exit("Erro: informe --observado, --focos ou os dois.")
    if args.observado_em_painel and not args.observado:
        sys.exit("Erro: --observado-em-painel precisa de --observado.")
    if args.diferenca and not args.observado:
        sys.exit("Erro: --diferenca precisa de --observado.")

    try:
        niveis = sorted(float(x) for x in args.contornos.split(",") if x)
    except ValueError:
        sys.exit(f"Erro: --contornos inválido: '{args.contornos}'.")

    prev, lat, lon, at_prev = le(args.previsto)
    if not args.sem_mascara:
        prev = rf_figura.mascara_oceano(prev, lat, lon)
    if args.observado:
        obs, lat_o, lon_o, at_obs = le(args.observado)
        obs = para_grade(obs, lat_o, lon_o, lat, lon)
        if not args.sem_mascara:
            obs = rf_figura.mascara_oceano(obs, lat, lon)
        # só compara onde os dois existem
        comum = np.isfinite(prev) & np.isfinite(obs)
        obs_c = np.where(comum, obs, np.nan)
        tit_obs = rf_figura.rotulo_do_arquivo(args.observado, at_obs)

    ci = rf_figura.condicao_inicial(args.previsto, at_prev)
    ci_texto = rf_figura.texto_ci(ci) if ci else ""
    tit_prev = titulo_de(args.previsto, at_prev, ci_texto)

    painel_focos = bool(args.focos and args.focos_em_painel)
    painel_obs = bool(args.observado and args.observado_em_painel)
    n_paineis = (1 + int(painel_obs) + int(args.diferenca)
                 + int(painel_focos))
    fig, eixos = plt.subplots(1, n_paineis, figsize=(7.4 * n_paineis, 7.6),
                              squeeze=False)
    ax = eixos[0][0]
    cmap, norm = rf_figura.escala(discreta=args.classes)
    extensao = [lon.min(), lon.max(), lat.min(), lat.max()]
    im = ax.imshow(prev, origin="lower", extent=extensao, cmap=cmap,
                   norm=norm, interpolation="nearest", aspect="auto")
    if args.observado:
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
            if args.escala_linhas == "rf":
                # mesma cor que o previsto tem naquele valor de RF
                cmap_rf, norm_rf = rf_figura.escala()
                cores = [cmap_rf(norm_rf(v)) for v in niveis]
            else:
                escala_l = colormaps[args.escala_linhas]
                pos = np.linspace(0.35, 1.0, len(niveis)) \
                    if len(niveis) > 1 else [0.8]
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
        leg_obs = ax.legend([Line2D([0], [0], color=c, lw=args.largura_linhas + 0.5,
                          linestyle=e, path_effects=halo)
                   for c, e in zip(cores[:len(niveis)], estilos)],
                  [f"Obs. {v:.2f}".replace(".", ",") for v in niveis],
                  title="RF observado", loc="lower left", fontsize=7,
                  title_fontsize=7, framealpha=0.85)
        ax.add_artist(leg_obs)
    if args.focos:
        ax_f = eixos[0][-1] if painel_focos else None
        texto_focos = desenha_focos(ax, args, prev, lat, lon, ax_f)
        if ax_f is not None:
            ax_f.set_title(texto_focos.replace(" — ", "\n", 1), fontsize=9)
            ax_f.set_xlabel("Longitude", fontsize=9)
            ax_f.tick_params(labelsize=7)
            ax_f.grid(True, color="0.85", linewidth=0.4, linestyle=":")
            ax_f.set_facecolor("white")
    linhas_tit = [f"Previsto (cores): {tit_prev}"]
    if args.observado:
        linhas_tit.append(f"Observado (linhas): {tit_obs}")
    if args.focos and not painel_focos:
        linhas_tit.append(texto_focos)
    ax.set_title("\n".join(linhas_tit), fontsize=9)
    ax.set_xlabel("Longitude", fontsize=9)
    ax.set_ylabel("Latitude", fontsize=9)
    ax.tick_params(labelsize=7)
    ax.grid(True, color="0.85", linewidth=0.4, linestyle=":")
    cb = fig.colorbar(im, ax=ax, orientation="horizontal", fraction=0.05,
                      pad=0.08, aspect=40, ticks=rf_figura.QUANTIDADES)
    cb.ax.set_xticklabels([f"{q:.2f}".replace(".", ",")
                           for q in rf_figura.QUANTIDADES], fontsize=7)
    rotulo_cb = "Risco de Fogo previsto"
    if args.observado:
        rotulo_cb += ("  •  linhas: RF observado = " + ", ".join(
            f"{v:.2f}".replace(".", ",") for v in niveis))
    if args.focos and not painel_focos:
        rotulo_cb += "  •  pontos: focos detectados"
    cb.set_label(rotulo_cb, fontsize=8)

    if painel_obs:
        ax_o = eixos[0][1]
        im_o = ax_o.imshow(obs_c, origin="lower", extent=extensao, cmap=cmap,
                           norm=norm, interpolation="nearest", aspect="auto")
        ax_o.set_title(f"RF observado: {tit_obs}", fontsize=9)
        ax_o.set_xlabel("Longitude", fontsize=9)
        ax_o.tick_params(labelsize=7)
        ax_o.grid(True, color="0.85", linewidth=0.4, linestyle=":")
        cb_o = fig.colorbar(im_o, ax=ax_o, orientation="horizontal",
                            fraction=0.05, pad=0.08, aspect=40,
                            ticks=rf_figura.QUANTIDADES)
        cb_o.ax.set_xticklabels([f"{q:.2f}".replace(".", ",")
                                 for q in rf_figura.QUANTIDADES], fontsize=7)
        cb_o.set_label("Risco de Fogo observado", fontsize=8)

    if args.diferenca:
        dif = obs_c - np.where(comum, prev, np.nan)
        ax2 = eixos[0][1 + int(painel_obs)]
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

    if not args.sem_costa:
        for ax_m in eixos[0]:
            ax_m.set_xlim(lon.min(), lon.max())
            ax_m.set_ylim(lat.min(), lat.max())
            rf_figura.linha_costa(ax_m)

    # Estatísticas simples nos pontos comuns
    if not args.observado:
        pass
    elif comum.any():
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
