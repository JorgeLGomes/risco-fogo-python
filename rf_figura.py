# -*- coding: utf-8 -*-
"""
rf_figura.py
============

Gera figuras PNG dos campos de Risco de Fogo (RF.OBS.*, RF.PREV.*,
médias mensais, etc.) com a **paleta oficial da operação**, idêntica ao
SLD do GeoServer (INPE_FireRiskModel_2.2):

    -999 (ausente)  transparente
    Mínimo   0,15   #17b617
    Baixo    0,40   #79f674
    Médio    0,70   #ffff82
    Alto     0,95   #ff2e00
    Crítico  1,00   #a70000

Como no SLD (``type="ramp"``), as cores são interpoladas linearmente
entre essas paradas. Use ``--classes`` para a versão discreta (uma cor
por faixa), útil quando se quer contar área por classe.

Uso
---
    # Um mapa por arquivo
    python3 rf_figura.py data/output/2.2/RF_OBS/netcdf/RF.OBS.MEDIA.202607.nc

    # Vários arquivos num painel único (ex.: médias mensais)
    python3 rf_figura.py data/output/2.2/RF_OBS/netcdf/RF.OBS.MEDIA.2026*.nc \
        --painel --saida rf_obs_mensal_2026.png

    # Todos os dias de um mês, num painel
    python3 rf_figura.py .../RF.OBS.202607*18.nc --painel --colunas 7

    # Só os meses (descarta o campo do período inteiro que o curinga pega)
    python3 rf_figura.py '.../RF.PREV.MEDIA.*.nc' --painel --sem-periodo

    # Só o campo do período inteiro
    python3 rf_figura.py '.../RF.PREV.MEDIA.*.nc' --so-periodo

Opções principais: --saida (arquivo ou pasta), --painel, --colunas,
--titulo, --dpi, --sem-mascara (não aplica a máscara de oceano),
--sem-costa (não desenha a linha continente/oceano),
--sem-periodo / --so-periodo (escopo: mensais/diários x período inteiro).

Requer matplotlib. A máscara de oceano usa o pacote global-land-mask
quando disponível (necessária apenas para campos gerados com
--sem-vegetacao, que não trazem a máscara d'água do mapa de vegetação).
"""

import argparse
import datetime as dt
import glob
import os
import re
import sys

import numpy as np

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                       # noqa: E402
from matplotlib.colors import (BoundaryNorm, LinearSegmentedColormap,
                               ListedColormap, Normalize)   # noqa: E402

# Paleta oficial da operação — mesma do SLD do GeoServer
# (INPE_FireRiskModel_2.2): pares (quantidade, cor, rótulo).
PALETA_SLD = [
    (0.15, "#17b617", "Mínimo"),
    (0.40, "#79f674", "Baixo"),
    (0.70, "#ffff82", "Médio"),
    (0.95, "#ff2e00", "Alto"),
    (1.00, "#a70000", "Crítico"),
]
QUANTIDADES = [q for q, _, _ in PALETA_SLD]
CORES = [c for _, c, _ in PALETA_SLD]
NOMES = [n for _, _, n in PALETA_SLD]
# Limites das faixas na versão discreta (--classes).
LIMITES = [0.0] + QUANTIDADES[:-1] + [1.0001]
ROTULOS = ["Mínimo\n0–0,15", "Baixo\n0,15–0,40", "Médio\n0,40–0,70",
           "Alto\n0,70–0,95", "Crítico\n0,95–1"]

# Classes do FWI (Canadian FWI System) — faixas usuais de perigo. Como o
# FWI não é limitado a 1, a escala é definida por limiares absolutos.
LIMITES_FWI = [0.0, 5.0, 12.0, 22.0, 35.0, 60.0]
CORES_FWI = ["#17b617", "#79f674", "#ffff82", "#ff2e00", "#a70000"]
ROTULOS_FWI = ["Muito baixo\n0–5", "Baixo\n5–12", "Moderado\n12–22",
               "Alto\n22–35", "Muito alto\n> 35"]


def escala_contagem(vmax):
    """Escala sequencial para os campos de frequência (dias ou %)."""
    from matplotlib import colormaps
    cmap = colormaps["YlOrRd"]
    return cmap, Normalize(vmin=0.0, vmax=float(vmax) if vmax else 1.0)


def escala_fwi():
    """Escala em classes para os campos do FWI (limiares absolutos)."""
    cmap = ListedColormap(CORES_FWI)
    return cmap, BoundaryNorm(LIMITES_FWI, cmap.N)


def escala(discreta=False):
    """Devolve (cmap, norm) na paleta oficial. Por padrão reproduz o
    ``type="ramp"`` do SLD (interpolação linear entre as paradas);
    ``discreta=True`` dá uma cor por faixa."""
    if discreta:
        cmap = ListedColormap(CORES)
        return cmap, BoundaryNorm(LIMITES, cmap.N)
    # Rampa: abaixo da primeira parada, a cor da primeira parada
    # (comportamento do GeoServer).
    paradas = [(0.0, CORES[0])] + [(q, c) for q, c in zip(QUANTIDADES, CORES)]
    cmap = LinearSegmentedColormap.from_list("rf_sld", paradas)
    return cmap, Normalize(vmin=0.0, vmax=1.0)

_RE_DATA = re.compile(r"(\d{8})(\d{2})?")


def le_campo(caminho, nome_var=None):
    """Lê um campo do pipeline: (campo 2D com NaN, lat, lon, atributos).

    ``nome_var`` escolhe a variável em arquivos com várias (componentes do
    FWI); por padrão usa a primeira — ou ``FWI``, se existir."""
    import xarray as xr
    with xr.open_dataset(caminho, decode_times=False) as ds:
        if nome_var and nome_var in ds.data_vars:
            nome = nome_var
        elif "dias" in ds.data_vars:          # arquivo de frequência
            nome = "dias"
        elif "FWI" in ds.data_vars:
            nome = "FWI"
        else:
            nome = next(iter(ds.data_vars))
        dados = np.asarray(ds[nome].values, dtype=np.float32)
        if dados.ndim == 3:
            dados = dados[0]
        dados = np.where(dados <= -998.0, np.nan, dados)
        lat = np.asarray(ds["lat"].values, dtype=np.float64)
        lon = np.asarray(ds["lon"].values, dtype=np.float64)
        atributos = dict(ds.attrs)
        atributos["_variavel"] = nome
    return dados, lat, lon, atributos


def rotulo_do_arquivo(caminho, atributos):
    """Título curto para o painel, a partir do nome do arquivo."""
    nome = os.path.basename(caminho)
    m_op = re.search(r"\.(FREQ\d+(?:\.\d+)?|P\d+)\.", nome)
    if m_op:
        marca = m_op.group(1)
        alvo = nome.split("." + marca + ".")[1].replace(".nc", "")
        op = (f"Dias ≥ {marca[4:]}" if marca.startswith("FREQ")
              else f"Percentil {marca[1:]}")
        dias = atributos.get("dias_agregados")
        if re.fullmatch(r"\d{6}", alvo):
            quando = dt.datetime.strptime(alvo, "%Y%m")
            texto = f"{op} — {quando:%m/%Y}"
        elif "-" in alvo:
            a, b = alvo.split("-")[:2]
            texto = (f"{op} — {dt.datetime.strptime(a, '%Y%m%d'):%d/%m/%Y} a "
                     f"{dt.datetime.strptime(b, '%Y%m%d'):%d/%m/%Y}")
        else:
            texto = f"{op} — {alvo}"
        return texto + (f" ({dias} dias)" if dias else "")

    if ".MEDIA." in nome or ".MAXIMO." in nome:
        op = "Média" if ".MEDIA." in nome else "Máximo"
        alvo = nome.split(".MEDIA." if ".MEDIA." in nome
                          else ".MAXIMO.")[1].replace(".nc", "")
        dias = atributos.get("dias_agregados")
        if re.fullmatch(r"\d{6}", alvo):               # AAAAMM
            quando = dt.datetime.strptime(alvo, "%Y%m")
            texto = f"{op} de {quando:%m/%Y}"
        elif "-" in alvo:                              # período
            a, b = alvo.split("-")[:2]
            texto = (f"{op} {dt.datetime.strptime(a, '%Y%m%d'):%d/%m/%Y} a "
                     f"{dt.datetime.strptime(b, '%Y%m%d'):%d/%m/%Y}")
        else:
            texto = f"{op} {alvo}"
        return texto + (f" ({dias} dias)" if dias else "")

    m = _RE_DATA.search(nome)
    if m:
        quando = dt.datetime.strptime(m.group(1), "%Y%m%d")
        hora = f" {m.group(2)} UTC" if m.group(2) else ""
        return f"{quando:%d/%m/%Y}{hora}"
    return nome.replace(".nc", "")


_RE_CI = re.compile(r"^(\d{10})$")


def condicao_inicial(caminho, atributos=None):
    """Data/hora da condição inicial (rodada do modelo) que gerou o campo,
    como datetime, ou None quando não se aplica (campos observados).

    Procura, nesta ordem: o atributo global ``condicao_inicial`` (ou
    ``modelo``) no formato AAAAMMDDHH e o nome da pasta do arquivo — o
    rf_previsto.py grava em .../netcdf/AAAAMMDDHH/, a data da rodada."""
    atributos = atributos or {}
    candidatos = [str(atributos.get(k, "")).strip()
                  for k in ("condicao_inicial", "modelo")]
    candidatos.append(os.path.basename(
        os.path.dirname(os.path.abspath(caminho))))
    for texto in candidatos:
        if _RE_CI.match(texto):
            try:
                return dt.datetime.strptime(texto, "%Y%m%d%H")
            except ValueError:
                continue
    return None


def texto_ci(ci):
    """Texto da condição inicial para o título, ex.: 'CI: 01/06/2026 00 UTC'."""
    return f"CI: {ci:%d/%m/%Y %H} UTC"


# Agrupamento de cada arquivo, pelo sufixo do nome:
#   periodo  ->  ...AAAAMMDD-AAAAMMDD.nc  (a rodada/período inteiro)
#   mensal   ->  ...AAAAMM.nc             (um mês-calendário)
#   diario   ->  ...AAAAMMDDHH.nc         (um dia/horário)
_RE_PERIODO = re.compile(r"\.\d{8}-\d{8}\.nc$")
_RE_MENSAL = re.compile(r"\.\d{6}\.nc$")


def agrupamento_do_arquivo(caminho):
    nome = os.path.basename(caminho)
    if _RE_PERIODO.search(nome):
        return "periodo"
    if _RE_MENSAL.search(nome):
        return "mensal"
    return "diario"


def dias_agregados(caminho):
    """Nº de campos que entraram na agregação (atributo ``dias_agregados``,
    gravado por todas as agregações do pipeline). Devolve None em arquivos
    que não são agregados — um mapa diário, por exemplo."""
    import xarray as xr
    with xr.open_dataset(caminho, decode_times=False) as ds:
        valor = ds.attrs.get("dias_agregados")
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def mascara_oceano(dados, lat, lon):
    """Aplica NaN sobre o oceano (útil para campos gerados sem o mapa de
    vegetação, que não trazem a máscara d'água). Sem o pacote
    global-land-mask, devolve o campo inalterado."""
    try:
        from global_land_mask import globe
    except ImportError:
        return dados
    grade_lon, grade_lat = np.meshgrid(lon, lat)
    terra = globe.is_land(grade_lat, np.where(grade_lon > 180.0,
                                              grade_lon - 360.0, grade_lon))
    return np.where(terra, dados, np.nan)


_AVISOU_COSTA = False


def linha_costa(ax, cor="0.25", largura=0.5):
    """Desenha a linha continente/oceano dentro dos limites atuais do eixo
    (chame depois de set_xlim/set_ylim). Usa o pacote global-land-mask
    (máscara de ~1 km), sem precisar de internet nem de shapefile.
    Devolve False (e avisa uma vez) se o pacote não estiver instalado."""
    global _AVISOU_COSTA
    try:
        from global_land_mask import globe
    except ImportError:
        if not _AVISOU_COSTA:
            print("AVISO: sem o pacote global-land-mask a linha de costa "
                  "não é desenhada (pip install global-land-mask).",
                  file=sys.stderr)
            _AVISOU_COSTA = True
        return False
    x0, x1 = sorted(ax.get_xlim())
    y0, y1 = sorted(ax.get_ylim())
    y0, y1 = max(y0, -89.99), min(y1, 89.99)
    passo = 0.05 if (x1 - x0) * (y1 - y0) <= 100 * 100 else 0.1
    lon = np.arange(x0, x1 + passo / 2, passo)
    lat = np.arange(y0, y1 + passo / 2, passo)
    glon, glat = np.meshgrid(lon, lat)
    glon = (glon + 180.0) % 360.0 - 180.0
    terra = globe.is_land(glat, glon).astype(np.float32)
    if terra.min() == terra.max():        # só terra ou só oceano
        return True
    ax.contour(lon, lat, terra, levels=[0.5], colors=cor,
               linewidths=largura, zorder=5)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    return True


def desenha(ax, dados, lat, lon, titulo, cmap, norm, costa=True,
            largura_costa=0.5):
    extensao = [lon.min(), lon.max(), lat.min(), lat.max()]
    ax.imshow(dados, origin="lower", extent=extensao, cmap=cmap, norm=norm,
              interpolation="nearest", aspect="auto")
    ax.set_title(titulo, fontsize=10, pad=4)
    ax.set_xlim(extensao[0], extensao[1])
    ax.set_ylim(extensao[2], extensao[3])
    ax.tick_params(labelsize=7)
    ax.grid(True, color="0.85", linewidth=0.4, linestyle=":")
    ax.set_facecolor("#eaf1f7")          # oceano/ausente
    if costa:
        linha_costa(ax, largura=largura_costa)


def main():
    parser = argparse.ArgumentParser(
        description="Gera figuras PNG dos campos de Risco de Fogo.")
    parser.add_argument("arquivos", nargs="+",
                        help="NetCDF do RF (aceita curingas do shell).")
    parser.add_argument("--saida", default=None,
                        help="Arquivo PNG (com --painel) ou pasta de "
                             "destino (padrão: ao lado de cada NetCDF).")
    parser.add_argument("--painel", action="store_true",
                        help="Junta todos os campos numa única figura.")
    parser.add_argument("--colunas", type=int, default=None,
                        help="Colunas do painel (padrão: automático).")
    parser.add_argument("--titulo", default=None,
                        help="Título geral da figura.")
    parser.add_argument("--dpi", type=int, default=140)
    parser.add_argument("--var", default=None,
                        help="Variável a plotar em arquivos com mais de "
                             "uma (ex.: FFMC, DMC, DC, ISI, BUI, FWI). "
                             "Padrão: FWI, se existir.")
    parser.add_argument("--escala-fwi", action="store_true",
                        help="Usa as classes do FWI (0–5–12–22–35) em vez "
                             "da escala 0–1 do RF. Ativada "
                             "automaticamente para arquivos FWI.*")
    parser.add_argument("--classes", action="store_true",
                        help="Usa as faixas discretas (uma cor por classe) "
                             "em vez da rampa interpolada do SLD oficial.")
    parser.add_argument("--sem-mascara", action="store_true",
                        help="Não aplica a máscara de oceano.")
    parser.add_argument("--sem-costa", action="store_true",
                        help="Não desenha a linha continente/oceano.")
    escopo = parser.add_mutually_exclusive_group()
    escopo.add_argument("--sem-periodo", action="store_true",
                        help="Ignora os arquivos que agregam o PERÍODO "
                             "INTEIRO (…AAAAMMDD-AAAAMMDD.nc), deixando "
                             "no painel só os mensais/diários — evita que "
                             "o mapa do período todo entre junto com os "
                             "meses num curinga como RF.PREV.MEDIA.*.nc.")
    escopo.add_argument("--so-periodo", action="store_true",
                        help="Plota SOMENTE o arquivo do período inteiro "
                             "(…AAAAMMDD-AAAAMMDD.nc).")
    parser.add_argument("--minimo-dias", type=int, default=None,
                        help="Ignora as agregações feitas com menos de N "
                             "campos (atributo dias_agregados) — descarta "
                             "os meses incompletos das pontas do horizonte, "
                             "ex.: --minimo-dias 20. Arquivos que não são "
                             "agregações (mapas diários) sempre entram.")
    parser.add_argument("--ci", default=None, metavar="AAAAMMDDHH",
                        help="Condição inicial a escrever no título, quando "
                             "não puder ser lida do arquivo (atributo "
                             "condicao_inicial ou pasta .../AAAAMMDDHH/).")
    parser.add_argument("--sem-ci", action="store_true",
                        help="Não escreve a condição inicial no título.")
    args = parser.parse_args()
    ci_fixa = None
    if args.ci:
        try:
            ci_fixa = dt.datetime.strptime(args.ci, "%Y%m%d%H")
        except ValueError:
            sys.exit(f"Erro: --ci deve ser AAAAMMDDHH (recebi '{args.ci}').")

    caminhos = []
    for padrao in args.arquivos:
        achados = sorted(glob.glob(padrao)) if any(c in padrao
                                                   for c in "*?[") else [padrao]
        caminhos.extend(achados)
    caminhos = [c for c in caminhos if c.endswith(".nc")]
    if not caminhos:
        sys.exit("Nenhum arquivo NetCDF encontrado.")

    # Escopo: separa os campos do período inteiro dos mensais/diários.
    if args.sem_periodo or args.so_periodo:
        antes = len(caminhos)
        selecionados = [c for c in caminhos
                        if (agrupamento_do_arquivo(c) == "periodo")
                        == bool(args.so_periodo)]
        if not selecionados:
            quais = sorted({agrupamento_do_arquivo(c) for c in caminhos})
            sys.exit(
                f"Erro: nenhum arquivo do escopo pedido "
                f"({'--so-periodo' if args.so_periodo else '--sem-periodo'})."
                f"\n  {antes} arquivo(s) encontrado(s), agrupamento(s): "
                f"{', '.join(quais)}."
                f"\n  Período inteiro = nome terminado em "
                f"AAAAMMDD-AAAAMMDD.nc; mensal = AAAAMM.nc.")
        if len(selecionados) != antes:
            print(f"Escopo: {len(selecionados)} de {antes} arquivo(s) "
                  f"({'período inteiro' if args.so_periodo else 'mensais/diários'}).")
        caminhos = selecionados

    # Meses incompletos: nas pontas do horizonte de uma rodada sazonal o
    # primeiro e o último mês têm poucos dias, e o mapa deles não é
    # comparável com o dos meses cheios.
    if args.minimo_dias is not None:
        minimo = int(args.minimo_dias)
        selecionados, descartados = [], []
        for caminho in caminhos:
            n = dias_agregados(caminho)
            if n is not None and n < minimo:
                descartados.append((os.path.basename(caminho), n))
            else:
                selecionados.append(caminho)
        if descartados:
            print(f"Descartado(s) por ter menos de {minimo} campo(s): "
                  + ", ".join(f"{nome} ({n})" for nome, n in descartados))
        if not selecionados:
            sys.exit(
                f"Erro: nenhum arquivo com pelo menos {minimo} campo(s) "
                f"agregado(s). Reduza --minimo-dias ou confira o atributo "
                f"dias_agregados dos arquivos.")
        caminhos = selecionados

    # Campos de frequência (variáveis "dias"/"frequencia") têm escala
    # própria — não são risco, são contagem.
    def _e_frequencia(caminho):
        import xarray as xr
        with xr.open_dataset(caminho, decode_times=False) as ds:
            return {"dias", "frequencia"} & set(ds.data_vars) != set()

    quais_freq = [c for c in caminhos if _e_frequencia(c)]
    usa_freq = len(quais_freq) == len(caminhos)
    if quais_freq and not usa_freq:
        # Uma figura tem uma única barra de cores: contagem de dias e risco
        # em [0,1] não podem dividir a mesma escala sem enganar quem lê.
        sys.exit(
            "Erro: os arquivos de FREQUÊNCIA (dias/% acima do limiar) usam "
            "uma escala de contagem, e os demais campos usam a escala de "
            "risco 0–1 — não dá para pôr os dois na mesma figura/painel.\n"
            "  Frequência: "
            + ", ".join(os.path.basename(c) for c in quais_freq[:3])
            + ("..." if len(quais_freq) > 3 else "")
            + "\n  -> gere uma figura para os arquivos FREQ* e outra para "
              "os demais (médias, percentis, diários).")

    usa_fwi = (not usa_freq) and (args.escala_fwi or all(
        os.path.basename(c).upper().startswith("FWI.") for c in caminhos))

    campos = []
    variavel_plotada = None
    for caminho in caminhos:
        dados, lat, lon, atributos = le_campo(caminho, args.var)
        if not args.sem_mascara:
            dados = mascara_oceano(dados, lat, lon)
        rot = rotulo_do_arquivo(caminho, atributos)
        variavel = atributos.get("_variavel", "FWI")
        if variavel_plotada is None:
            variavel_plotada = variavel
        if usa_freq:
            # o rótulo já diz "Dias >= L"; aqui basta distinguir a
            # contagem (dias) do percentual (frequencia)
            if variavel == "frequencia":
                rot = rot.replace("Dias ≥", "% dos dias ≥", 1)
        elif usa_fwi or args.var:
            rot = f"{variavel} — {rot}"
        ci = None if args.sem_ci else (ci_fixa or condicao_inicial(
            caminho, atributos))
        linha_ci = f"\n{texto_ci(ci)}" if ci else ""
        campos.append((caminho, dados, lat, lon, rot, linha_ci))

    if usa_freq:
        vmax = max(float(np.nanmax(c[1])) for c in campos
                   if np.isfinite(c[1]).any())
        cmap, norm = escala_contagem(vmax)
        limiar_txt = ""
        with __import__("xarray").open_dataset(caminhos[0]) as ds:
            limiar_txt = ds.attrs.get("limiar", "")
    elif usa_fwi:
        cmap, norm = escala_fwi()
    else:
        cmap, norm = escala(discreta=args.classes)

    def barra(fig, eixos):
        mapa = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
        if usa_freq:
            cb = fig.colorbar(mapa, ax=eixos, orientation="horizontal",
                              fraction=0.05, pad=0.10, aspect=40)
            rotulo_cb = ("Dias acima do limiar"
                         if variavel_plotada == "dias"
                         else "Frequência de dias acima do limiar (%)")
            if limiar_txt:
                rotulo_cb += f"  (limiar {limiar_txt})"
            cb.set_label(rotulo_cb, fontsize=9, labelpad=6)
        elif usa_fwi:
            marcas = [(LIMITES_FWI[i] + LIMITES_FWI[i + 1]) / 2
                      for i in range(len(CORES_FWI))]
            cb = fig.colorbar(mapa, ax=eixos, orientation="horizontal",
                              fraction=0.05, pad=0.10, aspect=40,
                              ticks=marcas, extend="max")
            cb.ax.set_xticklabels(ROTULOS_FWI, fontsize=8)
            cb.set_label("Fire Weather Index", fontsize=9, labelpad=6)
        elif args.classes:
            marcas = [(LIMITES[i] + LIMITES[i + 1]) / 2
                      for i in range(len(CORES))]
            cb = fig.colorbar(mapa, ax=eixos, orientation="horizontal",
                              fraction=0.05, pad=0.10, aspect=40,
                              ticks=marcas)
            cb.ax.set_xticklabels(ROTULOS, fontsize=8)
            cb.set_label("Risco de Fogo", fontsize=9, labelpad=6)
        else:
            # Rampa do SLD: números nas paradas e o nome da classe
            # centralizado em cada faixa (evita rótulos sobrepostos em
            # 0,95 e 1,00).
            cb = fig.colorbar(mapa, ax=eixos, orientation="horizontal",
                              fraction=0.05, pad=0.10, aspect=40,
                              ticks=QUANTIDADES)
            cb.ax.set_xticklabels([f"{q:.2f}".replace(".", ",")
                                   for q in QUANTIDADES], fontsize=7)
            faixas = [0.0] + QUANTIDADES
            for i, nome in enumerate(NOMES):
                meio = (faixas[i] + faixas[i + 1]) / 2
                cb.ax.text(meio, -2.3, nome, fontsize=8, ha="center",
                           va="top", transform=cb.ax.get_xaxis_transform())
            cb.set_label("Risco de Fogo", fontsize=9, labelpad=26)
        cb.outline.set_linewidth(0.5)

    if args.painel:
        n = len(campos)
        colunas = args.colunas or min(4, max(1, int(np.ceil(np.sqrt(n)))))
        linhas = int(np.ceil(n / colunas))
        fig, eixos = plt.subplots(linhas, colunas,
                                  figsize=(4.2 * colunas, 4.0 * linhas),
                                  squeeze=False)
        for i, (_, dados, lat, lon, rotulo, linha_ci) in enumerate(campos):
            desenha(eixos[i // colunas][i % colunas], dados, lat, lon,
                    rotulo + linha_ci, cmap, norm,
                    costa=not args.sem_costa, largura_costa=0.35)
        for j in range(n, linhas * colunas):
            eixos[j // colunas][j % colunas].axis("off")
        if args.titulo:
            fig.suptitle(args.titulo, fontsize=13, y=0.995)
        barra(fig, eixos.ravel().tolist())
        saida = args.saida or "rf_painel.png"
        if os.path.isdir(saida):
            saida = os.path.join(saida, "rf_painel.png")
        fig.savefig(saida, dpi=args.dpi, bbox_inches="tight")
        plt.close(fig)
        print(f"Figura: {saida}  ({n} campo(s))")
        return

    for caminho, dados, lat, lon, rotulo, linha_ci in campos:
        fig, ax = plt.subplots(figsize=(7.2, 7.0))
        desenha(ax, dados, lat, lon, (args.titulo or rotulo) + linha_ci,
                cmap, norm, costa=not args.sem_costa)
        ax.set_xlabel("Longitude", fontsize=9)
        ax.set_ylabel("Latitude", fontsize=9)
        barra(fig, [ax])
        if args.saida and not os.path.splitext(args.saida)[1]:
            os.makedirs(args.saida, exist_ok=True)
            saida = os.path.join(
                args.saida,
                os.path.basename(caminho).replace(".nc", ".png"))
        elif args.saida and len(campos) == 1:
            saida = args.saida
        else:
            saida = caminho.replace(".nc", ".png")
        fig.savefig(saida, dpi=args.dpi, bbox_inches="tight")
        plt.close(fig)
        print(f"Figura: {saida}")


if __name__ == "__main__":
    main()
