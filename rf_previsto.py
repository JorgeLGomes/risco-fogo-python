#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rf_previsto.py
==============

Risco de fogo previsto de 1 km para QUALQUER horizonte de previsão e
diferentes fontes de dados (GFS, Eta, BESM).

Generalização dos scripts rf_previsto_1_5dias.py (19 previsões a cada 6 h)
e rf_previsto_1_2_semanas.py (7 e 14 dias): os horizontes são informados na
linha de comando, como lista ou como intervalo, e todos os demais parâmetros
(fonte, rb máximo, diretório base, nome do produto, GeoTIFF, fogograma) são
configuráveis. Usa o mesmo núcleo de cálculo (rf_core.py).

Fontes de dados (--fonte, ver rf_fontes.py):
  - gfs  : até ~16 dias;
  - eta  : até 13 meses;
  - besm : até 13 meses.
Os acúmulos de precipitação de cada fonte podem vir em diferentes
frequências (1h, 12h, 1 dia) — são agregados para o passo diário.

SEM --fonte, o script usa a composição ORIGINAL dos produtos operacionais
(119 dias de IMERG observado + o acumulado do GFS do dia previsto).
COM --fonte, a série diária de 120 tempos que antecede cada data prevista
é montada de forma completa: IMERG observado até a véspera da rodada e
precipitação PREVISTA da fonte da rodada até a data válida — necessário
para horizontes longos (semanas a meses).

Exemplos de uso:

    # Um único horizonte: 36 horas após as 00 UTC de hoje
    python3 rf_previsto.py --horizontes 36h

    # Lista de horizontes: 1, 3, 7 e 14 dias às 18 UTC
    python3 rf_previsto.py --horizontes 18h,2d18h,6d18h,13d18h

    # Intervalo: de +6 h até +4 dias 18 UTC, a cada 6 h
    python3 rf_previsto.py --de 6h --ate 4d18h --passo 6h

    # Equivalente ao produto semanal, com fallback do GFS de 12 UTC
    python3 rf_previsto.py --horizontes 7d18h,14d18h --rb-max 0.8 --fallback-gfs

    # Eta: previsões mensais de 1 a 13 meses
    python3 rf_previsto.py --fonte eta --de 1m --ate 13m --passo 1m

    # BESM (acúmulos de 12 h agregados automaticamente): 6 meses
    python3 rf_previsto.py --fonte besm --horizontes 6m

    # Previsão sazonal: rodada do BESM de 01/06, risco agregado em SON
    # (RF diário de 01/09 a 30/11 -> média + frequência de dias >= 0,7)
    python3 rf_previsto.py --fonte besm --data-final 20260601 --alvo SON

    # Ajustando os padrões de nome/variáveis das fontes via JSON
    python3 rf_previsto.py --fonte eta --horizontes 3m --config-fontes fontes.json

Formato dos horizontes: "Nh" (horas), "Nd" (dias), "Nm" (meses de
calendário) e combinações "NmNdMh" — sempre contados a partir das 00 UTC
da data do modelo — ou uma data/hora absoluta "YYYYMMDDHH".
"""

import argparse
import datetime as dt
import os
import re
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import rf_config
import rf_core
import rf_fontes

# ---------------------------------------------------------------------------
# Valores padrão (mesma estrutura de diretórios da produção)
# ---------------------------------------------------------------------------

BASE_PADRAO = rf_config.BASE_PADRAO   # ver rf_config.py (RF_BASE/--config)
PRODUTO_PADRAO = "RF_PREV_CUSTOM"   # subdiretório de saída em data/output/2.2/
RB_MAXIMO_PADRAO = 0.9
JOBS_PADRAO = 4

_REGEX_HORIZONTE = re.compile(r"^(?:(\d+)m)?(?:(\d+)d)?(?:(\d+)h)?$")


# ---------------------------------------------------------------------------
# Interpretação dos horizontes
# ---------------------------------------------------------------------------

def soma_meses(data, meses):
    """Soma meses de calendário a um datetime (o dia é limitado ao último
    dia do mês de destino quando necessário, ex.: 31/jan + 1m = 28/fev)."""
    total = data.month - 1 + meses
    ano = data.year + total // 12
    mes = total % 12 + 1
    # último dia do mês de destino
    if mes == 12:
        ultimo = 31
    else:
        ultimo = (dt.datetime(ano, mes + 1, 1) - dt.timedelta(days=1)).day
    return data.replace(year=ano, month=mes, day=min(data.day, ultimo))


class Horizonte:
    """Horizonte relativo: meses de calendário + dias + horas."""

    def __init__(self, meses=0, dias=0, horas=0):
        self.meses = meses
        self.delta = dt.timedelta(days=dias, hours=horas)

    def aplica(self, inicio):
        return soma_meses(inicio, self.meses) + self.delta

    def positivo(self):
        return self.meses > 0 or self.delta > dt.timedelta(0)


def parse_horizonte(token):
    """Converte um token de horizonte em Horizonte (relativo) ou datetime
    (absoluto YYYYMMDDHH)."""
    token = token.strip().lower()
    if re.fullmatch(r"\d{10}", token):          # data/hora absoluta
        return dt.datetime.strptime(token, "%Y%m%d%H")
    m = _REGEX_HORIZONTE.fullmatch(token)
    if not m or all(g is None for g in m.groups()):
        raise argparse.ArgumentTypeError(
            f"Horizonte inválido: '{token}'. Use Nh, Nd, Nm e combinações "
            f"(ex.: 36h, 5d, 4d18h, 6m, 13m, 1m15d) ou YYYYMMDDHH.")
    return Horizonte(meses=int(m.group(1) or 0),
                     dias=int(m.group(2) or 0),
                     horas=int(m.group(3) or 0))


# ---------------------------------------------------------------------------
# Janela-alvo (período de interesse: trimestre, meses ou intervalo de datas)
# ---------------------------------------------------------------------------

_INICIAIS_MESES = "JFMAMJJASOND"
# Métricas geradas na janela-alvo quando nenhuma agregação foi pedida
# explicitamente: RF médio diário + frequência de dias com RF >= 0,7
# (classes "alto" e "crítico").
ALVO_FREQUENCIA_PADRAO = 0.7


def _ultimo_dia_mes(ano, mes):
    if mes == 12:
        return 31
    return (dt.datetime(ano, mes + 1, 1) - dt.timedelta(days=1)).day


def _inicio_sigla(sigla):
    """Índice (0-11) do 1º mês de uma sigla de meses consecutivos
    (SON, DJF, JJAS, ...)."""
    n = len(sigla)
    achados = [i for i in range(12)
               if all(sigla[k] == _INICIAIS_MESES[(i + k) % 12]
                      for k in range(n))]
    if len(achados) != 1:
        raise argparse.ArgumentTypeError(
            f"Sigla de meses inválida ou ambígua: '{sigla}' (use iniciais "
            f"de meses CONSECUTIVOS, em inglês: DJF, MAM, JJA, SON, JJAS...).")
    return achados[0]


def parse_janela_alvo(texto, data_rodada):
    """Interpreta a janela-alvo e devolve (inicio, fim, rotulo), com
    ``inicio`` e ``fim`` como datetimes às 00 UTC (dias inclusivos).

    Formatos aceitos:
      - sigla de meses consecutivos, com ou sem ano: ``SON``, ``SON2026``,
        ``DJF``, ``JJAS``. Sem ano, vale a PRIMEIRA ocorrência que começa
        depois da data da rodada (rodada 20260601 + SON -> set-nov/2026;
        rodada 20261015 + SON -> set-nov/2027). Com ano, o ano é o do 1º
        mês (DJF2026 = dez/2026 a fev/2027);
      - um mês ou intervalo de meses: ``202609`` ou ``202609-202611``;
      - intervalo de datas: ``20260901-20261130``.
    """
    t = str(texto).strip().upper()

    m = re.fullmatch(r"([A-Z]{2,12})(\d{4})?", t)
    if m:
        sigla, ano_txt = m.group(1), m.group(2)
        i = _inicio_sigla(sigla)
        n = len(sigla)

        def janela(ano):
            ini = dt.datetime(ano, i + 1, 1)
            fim_m = soma_meses(ini, n - 1)
            fim = fim_m.replace(day=_ultimo_dia_mes(fim_m.year, fim_m.month))
            return ini, fim

        if ano_txt:
            ano = int(ano_txt)
        else:
            ano = data_rodada.year
            if janela(ano)[0] <= data_rodada:
                ano += 1
        ini, fim = janela(ano)
        return ini, fim, f"{sigla}{ano:04d}"

    m = re.fullmatch(r"(\d{6})(?:-(\d{6}))?", t)
    if m:
        a = dt.datetime.strptime(m.group(1), "%Y%m")
        b = dt.datetime.strptime(m.group(2) or m.group(1), "%Y%m")
        fim = b.replace(day=_ultimo_dia_mes(b.year, b.month))
        rotulo = (m.group(1) if not m.group(2)
                  else f"{m.group(1)}-{m.group(2)}")
        ini = a
    else:
        m = re.fullmatch(r"(\d{8})-(\d{8})", t)
        if not m:
            raise argparse.ArgumentTypeError(
                f"Janela-alvo inválida: '{texto}'. Use uma sigla de meses "
                f"(SON, SON2026, DJF, JJAS), AAAAMM, AAAAMM-AAAAMM ou "
                f"AAAAMMDD-AAAAMMDD.")
        ini = dt.datetime.strptime(m.group(1), "%Y%m%d")
        fim = dt.datetime.strptime(m.group(2), "%Y%m%d")
        rotulo = f"{m.group(1)}-{m.group(2)}"
    if fim < ini:
        raise argparse.ArgumentTypeError(
            f"Janela-alvo invertida: '{texto}' (fim antes do início).")
    return ini, fim, rotulo


def previsoes_janela_alvo(args, inicio_modelo):
    """Datas de previsão da janela-alvo (--alvo): passo diário por padrão,
    de inicio a fim (inclusivos), descartando os dias que não são
    posteriores à rodada. Devolve (previsoes, inicio, fim, rotulo)."""
    try:
        ini, fim, rotulo = parse_janela_alvo(args.alvo, inicio_modelo)
    except argparse.ArgumentTypeError as exc:
        sys.exit(f"Erro: {exc}")
    passo = parse_horizonte(args.passo or "1d")
    if isinstance(passo, dt.datetime) or not passo.positivo():
        sys.exit("Erro: com --alvo, --passo deve ser um intervalo positivo "
                 "(ex.: 1d).")
    limite = fim + dt.timedelta(hours=23, minutes=59)
    previsoes = []
    n = 0
    while True:
        t = soma_meses(ini, passo.meses * n) + passo.delta * n
        if t > limite:
            break
        if t > inicio_modelo:
            previsoes.append(t)
        n += 1
    descartados = n - len(previsoes)
    if descartados:
        print(f"Aviso: {descartados} dia(s) da janela-alvo {rotulo} não são "
              f"posteriores à rodada ({inicio_modelo:%Y%m%d}) e foram "
              f"descartados.", file=sys.stderr)
    if not previsoes:
        sys.exit(f"Erro: a janela-alvo {rotulo} ({ini:%Y%m%d} a "
                 f"{fim:%Y%m%d}) termina antes da rodada "
                 f"({inicio_modelo:%Y%m%d}).")
    return previsoes, ini, fim, rotulo


def resolve_horizontes(args, inicio_modelo):
    """Monta a lista de datetimes de previsão a partir de --horizontes ou
    do intervalo --de/--ate/--passo — ou da janela-alvo (--alvo), que
    tem precedência sobre os horizontes."""
    if getattr(args, "alvo", None):
        if args.horizontes or args.de or args.ate:
            print("Aviso: --alvo definido; --horizontes/--de/--ate são "
                  "ignorados (a janela-alvo define as datas).",
                  file=sys.stderr)
        previsoes, ini, fim, rotulo = previsoes_janela_alvo(
            args, inicio_modelo)
        args.alvo_info = (ini, fim, rotulo)
        return previsoes

    previsoes = []

    if args.horizontes:
        for token in args.horizontes.split(","):
            h = parse_horizonte(token)
            previsoes.append(h if isinstance(h, dt.datetime)
                             else h.aplica(inicio_modelo))

    if args.de or args.ate:
        if not (args.de and args.ate):
            sys.exit("Erro: --de e --ate devem ser usados em conjunto.")
        de = parse_horizonte(args.de)
        ate = parse_horizonte(args.ate)
        passo = parse_horizonte(args.passo or "6h")
        for v in (de, ate, passo):
            if isinstance(v, dt.datetime):
                sys.exit("Erro: --de/--ate/--passo aceitam apenas horizontes "
                         "relativos (Nh, Nd, Nm e combinações).")
        if not passo.positivo():
            sys.exit("Erro: --passo deve ser positivo.")
        limite = ate.aplica(inicio_modelo)
        n = 0
        while True:
            # aplica o passo n vezes a partir de --de (preserva meses de
            # calendário: 1m,2m,3m... e não 30d,60d,90d)
            t = de.aplica(inicio_modelo)
            t = soma_meses(t, passo.meses * n) + passo.delta * n
            if t > limite:
                break
            previsoes.append(t)
            n += 1

    if not previsoes:
        sys.exit("Erro: informe os horizontes com --horizontes e/ou "
                 "--de/--ate/--passo. Ex.: --horizontes 24h,3d ou "
                 "--de 6h --ate 4d18h --passo 6h")

    # Remove duplicados preservando a ordem e valida.
    unicos = list(dict.fromkeys(previsoes))
    for prev in unicos:
        if prev <= inicio_modelo:
            sys.exit(f"Erro: a previsão {prev:%Y%m%d%H} não é posterior à "
                     f"rodada do modelo ({inicio_modelo:%Y%m%d%H}).")
    return unicos


# ---------------------------------------------------------------------------
# Localização dos arquivos do GFS (com fallback opcional)
# ---------------------------------------------------------------------------

def localiza_arquivo_gfs(dirin_gfs, prefixo, data_modelo, data_previsao,
                         fallback):
    """Retorna o caminho do arquivo do GFS para o horário pedido.

    Se o arquivo exato não existir e ``fallback`` estiver ativo, procura o
    mesmo dia em horários anteriores (de 6 em 6 h) e copia o arquivo
    encontrado para o nome esperado — generalização da cópia 12 UTC → 18 UTC
    do script semanal (o GFS fornece saídas apenas a cada 12 h após o
    10º dia de previsão).
    """
    esperado = os.path.join(
        dirin_gfs, f"{prefixo}.{data_modelo}.{data_previsao}.nc")
    if os.path.exists(esperado) or not fallback:
        return esperado

    valido = dt.datetime.strptime(data_previsao, "%Y%m%d%H")
    candidato_dt = valido - dt.timedelta(hours=6)
    while candidato_dt.date() == valido.date():
        candidato = os.path.join(
            dirin_gfs,
            f"{prefixo}.{data_modelo}.{candidato_dt:%Y%m%d%H}.nc")
        if os.path.exists(candidato):
            shutil.copy2(candidato, esperado)
            print(f"Fallback GFS: {os.path.basename(candidato)} -> "
                  f"{os.path.basename(esperado)}")
            return esperado
        candidato_dt -= dt.timedelta(hours=6)

    return esperado   # não encontrado: o worker registrará o erro no log


# ---------------------------------------------------------------------------
# Função executada em paralelo para cada horário de previsão
# ---------------------------------------------------------------------------

def processa_previsao(parametros):
    """Calcula o RF de um horário de previsão.

    Dois modos:
      - legado (sem --fonte): composição original — lista de arquivos com
        119 IMERG + o acumulado do GFS do dia previsto;
      - multifonte (com --fonte): série diária completa de 120 tempos
        montada pelo rf_fontes (IMERG observado + previsão da fonte),
        com T/UR lidos da própria fonte.
    """
    data_modelo = parametros["data_modelo"]
    data_previsao = parametros["data_previsao"]
    arquivo_log = os.path.join(parametros["dir_log"],
                               f"log.{data_modelo}.{data_previsao}")

    try:
        with open(arquivo_log, "a") as flog:
            def log(msg=""):
                flog.write(str(msg) + "\n")
                flog.flush()

            if parametros.get("fonte") is None:
                # ----- modo legado (idêntico aos produtos operacionais)
                rf_core.calcula_risco_fogo(
                    arquivo_temp_ur=parametros["arquivo_temp_ur"],
                    lista_arquivos_prec=parametros["lista_arquivos_prec"],
                    arquivo_mapa_veg=parametros["arquivo_mapa_veg"],
                    arquivo_topografia=parametros["arquivo_topografia"],
                    arquivo_saida=parametros["arquivo_saida"],
                    data_previsao=data_previsao,
                    rb_maximo=parametros["rb_maximo"],
                    nome_var_precip=parametros.get("nome_var_precip", "prec"),
                    recorte_precip=parametros.get("recorte_precip"),
                    log=log,
                    usar_vegetacao=parametros.get("usar_vegetacao", True),
                    usar_topografia=parametros.get("usar_topografia", True),
                    correcao_ur=parametros.get("correcao_ur", "ncl"),
                    classe_veg_uniforme=parametros.get("classe_veg_uniforme", 4),
                )
            else:
                # ----- modo multifonte (GFS/Eta/BESM, qualquer frequência)
                if parametros.get("config"):
                    cfg_w = rf_config.carrega(parametros["config"])
                    if cfg_w["fontes"]:
                        rf_fontes.carrega_fontes_dict(cfg_w["fontes"])
                if parametros.get("config_fontes"):
                    rf_fontes.carrega_fontes_json(parametros["config_fontes"])
                fonte = rf_fontes.FONTES[parametros["fonte"]]

                cfg_precip = parametros.get("precipitacao")

                def caminho_imerg_fn(dia):
                    return rf_config.caminho_precipitacao(
                        parametros["base"], parametros["caminhos"], dia,
                        cfg_precip)

                log("")
                log(f"Montando a série diária de precipitação "
                    f"(fonte: {fonte.nome}, freq: {fonte.freq_prec}).")
                precip, lat_prec, lon_prec, _ = rf_fontes.serie_precipitacao(
                    fonte=fonte,
                    dirin_fonte=parametros["dirin_fonte"],
                    dirin_imerg=parametros["dirin_imerg"],
                    modelo=data_modelo,
                    data_previsao=data_previsao,
                    n_dias=rf_core.ND_ESPERADO,
                    log=log,
                    caminho_imerg_fn=caminho_imerg_fn,
                    var_imerg=rf_config.variavel_precipitacao(cfg_precip),
                    recorte_imerg=rf_config.recorte_precipitacao(cfg_precip),
                )

                log("")
                log("Lendo temperatura e umidade relativa da fonte.")
                t2m, ur2m, lat_met, lon_met = rf_fontes.temp_ur_previstos(
                    fonte, parametros["dirin_fonte"], data_modelo,
                    data_previsao)

                rf_core.calcula_risco_fogo_dados(
                    precip_invertida=precip[::-1],   # NCL: tempo invertido
                    lat_prec=lat_prec, lon_prec=lon_prec,
                    t2m=t2m, ur2m=ur2m,
                    lat_met=lat_met, lon_met=lon_met,
                    arquivo_mapa_veg=parametros["arquivo_mapa_veg"],
                    arquivo_topografia=parametros["arquivo_topografia"],
                    arquivo_saida=parametros["arquivo_saida"],
                    data_previsao=data_previsao,
                    rb_maximo=parametros["rb_maximo"],
                    log=log,
                    usar_vegetacao=parametros.get("usar_vegetacao", True),
                    usar_topografia=parametros.get("usar_topografia", True),
                    correcao_ur=parametros.get("correcao_ur", "ncl"),
                    classe_veg_uniforme=parametros.get("classe_veg_uniforme", 4),
                )
        return (data_previsao, True, "")
    except Exception as exc:  # noqa: BLE001 - registra qualquer falha no log
        with open(arquivo_log, "a") as flog:
            flog.write(f"ERRO: {exc}\n")
        return (data_previsao, False, str(exc))


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def main():
    # ------------------------------------------------------------------
    # Fase 1: só o --config, para carregar o YAML antes dos demais
    # argumentos (precedência: linha de comando > YAML > padrões).
    # ------------------------------------------------------------------
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", default=None)
    args_pre, _ = pre.parse_known_args()

    if args_pre.config:
        cfg = rf_config.carrega(args_pre.config)
    else:
        cfg = rf_config.padrao()
    if cfg["fontes"]:
        rf_fontes.carrega_fontes_dict(cfg["fontes"])

    parser = argparse.ArgumentParser(
        description="Risco de fogo previsto para qualquer horizonte de "
                    "previsão.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemplos:\n"
            "  rf_previsto.py --horizontes 36h\n"
            "  rf_previsto.py --horizontes 18h,2d18h,6d18h,13d18h\n"
            "  rf_previsto.py --de 6h --ate 4d18h --passo 6h\n"
            "  rf_previsto.py --horizontes 7d18h,14d18h --rb-max 0.8 "
            "--fallback-gfs\n"))
    parser.add_argument("--horizontes", default=None,
                        help="Lista de horizontes separados por vírgula "
                             "(Nh, Nd, NdMh ou YYYYMMDDHH). "
                             "Ex.: 24h,3d,7d18h")
    parser.add_argument("--alvo", default=None,
                        help="Janela-alvo da previsão: calcula o RF de "
                             "cada dia do período (passo 1d, ajustável com "
                             "--passo) e agrega no período inteiro. Ex.: "
                             "SON (próximo set-out-nov após a rodada), "
                             "SON2026, DJF2026 (dez/26-fev/27), JJAS, "
                             "202609-202611 ou 20260901-20261130. Sem "
                             "--media/--maximo/--frequencia/--percentil, "
                             "gera a MÉDIA e a FREQUÊNCIA de dias com RF >= "
                             f"{ALVO_FREQUENCIA_PADRAO} "
                             "(RF.PREV.MEDIA.SON2026.nc, "
                             "RF.PREV.FREQ0.7.SON2026.nc). Substitui "
                             "--horizontes/--de/--ate.")
    parser.add_argument("--de", default=None,
                        help="Início do intervalo de horizontes (ex.: 6h).")
    parser.add_argument("--ate", default=None,
                        help="Fim do intervalo de horizontes (ex.: 4d18h).")
    parser.add_argument("--passo", default=None,
                        help="Passo do intervalo (padrão: 6h).")
    parser.add_argument("--data-final", default=None,
                        help="Data da rodada YYYYMMDD (padrão: hoje). "
                             "Aceita também 'hoje' explicitamente — útil no "
                             "YAML para fixar a data do sistema com "
                             "horizontes pré-estabelecidos. O modelo é "
                             "sempre a rodada das 00 UTC.")
    parser.add_argument("--fonte", default=None,
                        help="Fonte de previsão (gfs, eta, besm ou outra "
                             "definida via --config-fontes). Sem esta "
                             "opção, usa a composição original dos produtos "
                             "operacionais (GFS, horizonte de até ~16 dias). "
                             "Com ela, monta a série diária completa "
                             "IMERG+previsão — necessário para horizontes "
                             "longos (Eta/BESM até 13 meses). O valor "
                             "'padrao' (ou 'legado'/'nenhuma') força a "
                             "composição original do GFS mesmo que o YAML "
                             "defina uma fonte.")
    parser.add_argument("--config-fontes", default=None,
                        help="Arquivo JSON que ajusta/acrescenta fontes "
                             "(padrões de nome, variáveis, frequência dos "
                             "acúmulos, unidades). Ver rf_fontes.py.")
    parser.add_argument("--rb-max", type=float, default=RB_MAXIMO_PADRAO,
                        help=f"Risco básico máximo (padrão: "
                             f"{RB_MAXIMO_PADRAO}; o produto semanal usa 0.8).")
    parser.add_argument("--produto", default=PRODUTO_PADRAO,
                        help=f"Nome do subdiretório de saída em "
                             f"data/output/2.2/ (padrão: {PRODUTO_PADRAO}).")
    parser.add_argument("--base", default=BASE_PADRAO,
                        help=f"Diretório base do modelo (padrão: {BASE_PADRAO}).")
    parser.add_argument("--jobs", type=int, default=JOBS_PADRAO,
                        help=f"Número de processos paralelos (padrão: "
                             f"{JOBS_PADRAO}).")
    parser.add_argument("--fallback-gfs", action="store_true",
                        help="Se o arquivo do GFS do horário exato não "
                             "existir, usa o horário anterior do mesmo dia "
                             "(ex.: 12 UTC no lugar de 18 UTC, como no "
                             "produto semanal).")
    parser.add_argument("--sem-tif", action="store_true",
                        help="Não gera os GeoTIFF (apenas NetCDF).")
    parser.add_argument("--fogograma", action="store_true",
                        help="Gera também um único NetCDF com todos os "
                             "horizontes (mergetime).")
    parser.add_argument("--sem-vegetacao", action="store_true",
                        help="Análise de sensibilidade: desliga o efeito da "
                             "vegetação. O mapa de vegetação NÃO é lido "
                             "(o arquivo é dispensado): classe uniforme "
                             "--classe-veg em todos os pontos e saída na "
                             "grade da precipitação (sem máscara d'água). "
                             "O produto ganha o sufixo _SEMVEG.")
    parser.add_argument("--sem-topografia", action="store_true",
                        help="Análise de sensibilidade: desliga o Fator "
                             "Topográfico (FTOP=1; o arquivo de topografia "
                             "nem é lido). O produto ganha o sufixo _SEMTOPO.")
    parser.add_argument("--classe-veg", type=int, default=4,
                        help="Classe usada com --sem-vegetacao (padrão 4: "
                             "A=2.4, PSE_max=75).")
    parser.add_argument("--correcao-ur", default="ncl",
                        choices=sorted(rf_core.FATOR_UR),
                        help="Escala da UR no Fator de Umidade: 'ncl' "
                             "(padrão, idêntico à operação — UR em fração, "
                             "FU quase constante), 'decimos' ou "
                             "'percentual' (UR em %%). Não-'ncl' acrescenta "
                             "sufixo ao produto.")
    parser.add_argument("--media-mensal", action="store_true",
                        help="Gera o RF MÉDIO de cada mês-calendário "
                             "coberto pelas previsões "
                             "(RF.PREV.MEDIA.AAAAMM.nc). Combine com um "
                             "passo diário (--passo 1d) para ter a média "
                             "mensal de fato — típico das rodadas sazonais "
                             "(Eta/BESM).")
    parser.add_argument("--media", action="store_true",
                        help="Gera o RF médio de TODAS as previsões da "
                             "rodada (RF.PREV.MEDIA.{ini}-{fim}.nc).")
    parser.add_argument("--maximo", action="store_true",
                        help="Nas agregações, usa o MÁXIMO em vez da média "
                             "(arquivos RF.PREV.MAXIMO.*).")
    parser.add_argument("--frequencia", type=float, default=None,
                        help="Gera também a FREQUÊNCIA de previsões com "
                             "valor >= LIMIAR (nº e %%) — ex.: "
                             "--frequencia 0.7. Arquivos "
                             "RF.PREV.FREQ<limiar>.*")
    parser.add_argument("--percentil", type=float, default=None,
                        help="Gera também o PERCENTIL da distribuição das "
                             "previsões (0–100). Arquivos RF.PREV.P<N>.*")
    parser.add_argument("--minimo-dias", type=int, default=None,
                        help="Não agrega os meses com menos de N previsões "
                             "— descarta os meses incompletos das pontas do "
                             "horizonte (ex.: --minimo-dias 20, para não "
                             "gerar o mapa do último mês que só tem 2 dias).")
    parser.add_argument("--so-agrega", action="store_true",
                        help="Não calcula nada: apenas agrega os arquivos "
                             "de previsão já existentes da rodada.")
    parser.add_argument("--precipitacao", default=None,
                        choices=list(rf_config.FONTES_PRECIPITACAO),
                        help="Fonte da precipitação OBSERVADA da janela de "
                             "120 dias: 'imerg' (padrão) ou 'mswep'. "
                             "Padrão: seção 'precipitacao' do config.")
    parser.add_argument("--modo-precipitacao", default=None,
                        choices=["in_loco", "convertido"],
                        help="Leitura do MSWEP: 'in_loco' (originais "
                             "globais) ou 'convertido' (prepara_mswep.py).")
    parser.add_argument("--config", default=None,
                        help="Arquivo de configuração YAML (ou JSON) dos "
                             "dados de entrada: base, caminhos (IMERG, "
                             "vegetação, topografia), fontes e padrões de "
                             "execução. A linha de comando prevalece sobre "
                             "o arquivo. Ver rf_config.py e "
                             "config_exemplo.yaml.")

    # Aplica os padrões vindos da seção "execucao" do YAML: eles substituem
    # os padrões embutidos, mas continuam sendo sobrepostos pela CLI.
    exec_cfg = dict(cfg["execucao"])
    if "base" not in exec_cfg:
        exec_cfg["base"] = cfg["base"]
    parser.set_defaults(**exec_cfg)

    args = parser.parse_args()

    tempo_inicial = time.time()

    if args.config_fontes:
        rf_fontes.carrega_fontes_json(args.config_fontes)

    fonte = None
    # Valores especiais que forçam a composição legada do GFS (fonte
    # nenhuma) mesmo que o YAML tenha definido uma fonte — útil para
    # sobrepor "execucao: fonte: besm" sem editar o arquivo.
    if args.fonte and str(args.fonte).lower() in (
            "padrao", "padrão", "legado", "nenhuma", "none"):
        args.fonte = None
    if args.fonte:
        nome_fonte = args.fonte.lower()
        if nome_fonte not in rf_fontes.FONTES:
            sys.exit(f"Erro: fonte '{args.fonte}' desconhecida. Disponíveis: "
                     f"{', '.join(sorted(rf_fontes.FONTES))} "
                     f"(acrescente outras via --config-fontes).")
        fonte = rf_fontes.FONTES[nome_fonte]

    base = args.base.rstrip("/")
    caminhos = cfg["caminhos"]

    # Fonte da precipitação OBSERVADA (a parte da janela de 120 dias
    # anterior à rodada): CLI > seção 'precipitacao' > padrão (IMERG).
    cfg_precip = dict(cfg.get("precipitacao")
                      or rf_config.PRECIPITACAO_PADRAO)
    if args.precipitacao:
        cfg_precip["fonte"] = args.precipitacao
    if args.modo_precipitacao:
        cfg_precip["modo"] = args.modo_precipitacao
    rf_config.valida_precipitacao(cfg_precip)
    nome_var_precip = rf_config.variavel_precipitacao(cfg_precip)
    recorte_precip = rf_config.recorte_precipitacao(cfg_precip)

    dirin_imerg = rf_config.resolve(base, caminhos["imerg_dir"])
    dir_log = rf_config.resolve(base, caminhos["log"])
    arq_topografia = rf_config.resolve(base, caminhos["topografia"])

    # -----------------------------------------------------------------------
    # Datas
    # -----------------------------------------------------------------------
    # "hoje" / "auto" / "sistema" (ou vazio) = data do sistema; assim o
    # YAML pode declarar explicitamente uma rodada diária operacional com
    # horizontes pré-estabelecidos (execucao: data_final: hoje).
    if args.data_final and str(args.data_final).lower() not in (
            "hoje", "auto", "sistema"):
        hoje = dt.datetime.strptime(str(args.data_final), "%Y%m%d")
    else:
        hoje = dt.datetime.now().replace(hour=0, minute=0, second=0,
                                         microsecond=0)

    data_final = hoje.strftime("%Y%m%d")
    data_inicial_dt = hoje - dt.timedelta(days=119)
    data_modelo = data_final + "00"

    previsoes = resolve_horizontes(args, hoje)

    # Valida o alcance da fonte.
    if fonte is not None:
        for prev in previsoes:
            alcance = (prev - hoje).days
            if alcance > fonte.horizonte_max_dias:
                sys.exit(f"Erro: a previsão {prev:%Y%m%d%H} (+{alcance} dias) "
                         f"excede o alcance da fonte '{fonte.nome}' "
                         f"({fonte.horizonte_max_dias} dias).")

    ano = int(data_final[:4])
    ano_mapa_veg = "2019" if ano >= 2020 else str(ano)
    arquivo_mapa_veg = rf_config.resolve(
        base, caminhos["mapa_vegetacao"].format(ano_veg=ano_mapa_veg))

    # Nome do produto: com fonte, o padrão passa a incluir o nome dela.
    produto = args.produto
    if fonte is not None and produto == PRODUTO_PADRAO:
        produto = f"RF_PREV_{fonte.nome.upper()}"
    # Sensibilidade: sufixos automáticos para nunca misturar com a rodada
    # de referência.
    if args.sem_vegetacao:
        produto += "_SEMVEG"
    if args.sem_topografia:
        produto += "_SEMTOPO"
    if args.correcao_ur != "ncl":
        produto += "_UR" + args.correcao_ur.upper()[:3]
    produto += rf_config.sufixo_precipitacao(cfg_precip)

    dirin_gfs = f"{base}/data/output/2.2/GFS/netcdf/{data_modelo}"
    if fonte is not None:
        dirin_fonte = f"{base}/data/output/2.2/" + fonte.subdir.format(
            modelo=data_modelo)
    else:
        dirin_fonte = dirin_gfs
    dir_output_netcdf = f"{base}/data/output/2.2/{produto}/netcdf/{data_modelo}"
    dir_output_tif = f"{base}/data/output/2.2/{produto}/tif/{data_modelo}"
    dir_fogograma = f"{base}/data/output/2.2/fogograma"

    os.makedirs(dir_output_netcdf, exist_ok=True)
    if not args.sem_tif:
        os.makedirs(dir_output_tif, exist_ok=True)
    os.makedirs(dir_log, exist_ok=True)

    print("inicio: >>>" + data_inicial_dt.strftime("%Y%m%d"))
    print("fim: >>>>>>" + data_final)
    print("modelo: >>>" + data_modelo)
    print("fonte: >>>>" + (fonte.nome if fonte else "gfs (composição legada)"))
    if getattr(args, "alvo_info", None):
        ini_a, fim_a, rot_a = args.alvo_info
        print(f"alvo: >>>>>{rot_a} ({ini_a:%Y%m%d} a {fim_a:%Y%m%d}; "
              f"{len(previsoes)} previsões, antecedência "
              f"{(previsoes[0] - hoje).days} a {(previsoes[-1] - hoje).days}"
              f" dias)")
    else:
        print("previsoes: >" + ", ".join(p.strftime("%Y%m%d%H")
                                         for p in previsoes))
    print("precip.: >>" + rf_config.descricao_precipitacao(cfg_precip))
    print("rb_max: >>>" + str(args.rb_max))
    print("produto: >>" + produto)

    # -----------------------------------------------------------------------
    # Modo legado: lista dos 119 arquivos diários do IMERG
    # (no modo multifonte a série é montada dentro de cada trabalho)
    # -----------------------------------------------------------------------
    lista_imerg = []
    if fonte is None:
        faltantes = []
        data_corrente = data_inicial_dt
        while data_corrente < hoje:
            caminho = rf_config.caminho_precipitacao(
                base, caminhos, data_corrente, cfg_precip)
            if os.path.exists(caminho):
                lista_imerg.append(caminho)
            else:
                faltantes.append(caminho)
            data_corrente += dt.timedelta(days=1)

        if faltantes:
            with open("log.falta.arquivos.prev.prec.txt", "a") as flog:
                flog.write("\n".join(faltantes) + "\n")
            print(f"Aviso: {len(faltantes)} arquivo(s) de precipitação "
                  f"observada ({cfg_precip['fonte'].upper()}) faltando "
                  f"(ver log.falta.arquivos.prev.prec.txt)", file=sys.stderr)

    # -----------------------------------------------------------------------
    # Monta a lista de trabalhos, um por horizonte pedido
    # -----------------------------------------------------------------------
    trabalhos = []
    for previsao_dt in previsoes:
        data_previsao = previsao_dt.strftime("%Y%m%d%H")

        trabalho = {
            "data_modelo": data_modelo,
            "data_previsao": data_previsao,
            "arquivo_mapa_veg": arquivo_mapa_veg,
            "arquivo_topografia": arq_topografia,
            "arquivo_saida": os.path.join(
                dir_output_netcdf, f"RF.PREV.{data_previsao}.nc"),
            "rb_maximo": args.rb_max,
            "dir_log": dir_log,
            "usar_vegetacao": not args.sem_vegetacao,
            "usar_topografia": not args.sem_topografia,
            "classe_veg_uniforme": args.classe_veg,
            "correcao_ur": args.correcao_ur,
            "fonte": fonte.nome if fonte else None,
            "config_fontes": args.config_fontes,
            "config": args.config,
            "dirin_fonte": dirin_fonte,
            "dirin_imerg": dirin_imerg,
            "precipitacao": cfg_precip,
            "nome_var_precip": nome_var_precip,
            "recorte_precip": recorte_precip,
            "base": base,
            "caminhos": caminhos,
        }

        if fonte is None:
            trabalho["arquivo_temp_ur"] = localiza_arquivo_gfs(
                dirin_gfs, "GFS.PREV.TEMP2m.RH2m", data_modelo,
                data_previsao, args.fallback_gfs)
            arquivo_prec_gfs = localiza_arquivo_gfs(
                dirin_gfs, "GFS.PREV.PREC", data_modelo, data_previsao,
                args.fallback_gfs)
            trabalho["lista_arquivos_prec"] = lista_imerg + [arquivo_prec_gfs]

        trabalhos.append(trabalho)

    # -----------------------------------------------------------------------
    # Só agregar (não recalcula): usa os arquivos já existentes da rodada
    # -----------------------------------------------------------------------
    if args.so_agrega:
        print("(--so-agrega: usando os arquivos de previsão já existentes)")
        agrega_previsoes(args, previsoes, dir_output_netcdf)
        return

    # -----------------------------------------------------------------------
    # Executa os cálculos em paralelo
    # -----------------------------------------------------------------------
    with ProcessPoolExecutor(max_workers=args.jobs) as executor:
        resultados = list(executor.map(processa_previsao, trabalhos))

    falhas = [r for r in resultados if not r[1]]
    for data_previsao, _, erro in falhas:
        print(f"ERRO na previsão {data_previsao}: {erro}", file=sys.stderr)

    gerados = [t["arquivo_saida"] for t in trabalhos
               if os.path.exists(t["arquivo_saida"])]
    if len(gerados) != len(trabalhos):
        print(f" PROBLEMA - FALTAM ARQUIVOS EM {dir_output_netcdf}")
        sys.exit(1)

    # -----------------------------------------------------------------------
    # GeoTIFF por horizonte
    # -----------------------------------------------------------------------
    if not args.sem_tif:
        for trabalho in trabalhos:
            data_previsao = trabalho["data_previsao"]
            arquivo_tif = os.path.join(
                dir_output_tif, f"RF.PREV.{data_previsao}.tif")
            rf_core.netcdf_para_geotiff(trabalho["arquivo_saida"], arquivo_tif)
            print(f"TIF gerado: {arquivo_tif}")

    # -----------------------------------------------------------------------
    # Fogograma opcional (todos os horizontes em um único NetCDF)
    # -----------------------------------------------------------------------
    if args.fogograma:
        os.makedirs(dir_fogograma, exist_ok=True)
        arquivo_fogograma = os.path.join(
            dir_fogograma, f"RF.PREV.{produto}.{data_modelo}.nc")
        rf_core.mergetime(gerados, arquivo_fogograma)
        print(f"Fogograma gerado: {arquivo_fogograma}")

    # -----------------------------------------------------------------------
    # Agregações opcionais (média mensal / média da rodada)
    # -----------------------------------------------------------------------
    agrega_previsoes(args, previsoes, dir_output_netcdf)

    decorrido = int(time.time() - tempo_inicial)
    print(" Tempo gasto: "
          + str(dt.timedelta(seconds=decorrido)).rjust(8, "0"))


def agrega_previsoes(args, previsoes, dir_output_netcdf):
    """Executa --media-mensal e --media sobre os arquivos de previsão
    existentes da rodada. Os campos são agrupados pela DATA VÁLIDA de cada
    previsão — com passo diário, o resultado é a média mensal do RF."""
    alvo_info = getattr(args, "alvo_info", None)
    if alvo_info and not rf_core.operacoes_pedidas(args):
        # Janela-alvo sem agregação explícita: média + frequência padrão.
        args.media = True
        args.frequencia = ALVO_FREQUENCIA_PADRAO
    operacoes = rf_core.operacoes_pedidas(args)
    if not operacoes:
        return
    # --frequencia/--percentil sozinhos valem para toda a rodada; com
    # --alvo o período (a janela inteira) é sempre agregado.
    faz_periodo = bool(alvo_info) or args.media or not args.media_mensal

    def caminho(previsao_dt):
        return os.path.join(dir_output_netcdf,
                            f"RF.PREV.{previsao_dt:%Y%m%d%H}.nc")

    disponiveis = [p for p in previsoes if os.path.exists(caminho(p))]
    if not disponiveis:
        print("Agregação: nenhum arquivo de previsão encontrado.",
              file=sys.stderr)
        return

    def executa(caminhos, sufixo, rotulo_titulo, quando, quantos):
        """Todas as métricas pedidas para um agrupamento, numa passagem
        pelos arquivos (evita reler a série a cada métrica)."""
        pedidos = [
            (operacao,
             extra,
             os.path.join(dir_output_netcdf, f"RF.PREV.{rotulo}.{sufixo}.nc"),
             f"Risco de fogo previsto — {rotulo} de {rotulo_titulo} "
             f"({quantos} previsões)")
            for rotulo, operacao, extra in operacoes]
        for (rotulo, _, _), (saida, usados) in zip(
                operacoes, rf_core.agrega_varias(caminhos, pedidos,
                                                 data_ref=quando)):
            print(f"{rotulo} {rotulo_titulo} ({usados} previsões): {saida}")

    minimo = int(getattr(args, "minimo_dias", 0) or 0)
    if args.media_mensal:
        for (ano, mes), do_mes in rf_core.agrupa_por_mes(disponiveis):
            # Meses incompletos das pontas do horizonte: o mapa de um mês
            # com 2 dias não é comparável com o dos meses cheios.
            if minimo and len(do_mes) < minimo:
                print(f"{ano:04d}-{mes:02d}: {len(do_mes)} previsão(ões) "
                      f"(< {minimo}) — mês incompleto, não agregado.")
                continue
            executa([caminho(p) for p in do_mes],
                    f"{ano:04d}{mes:02d}", f"{ano:04d}-{mes:02d}",
                    do_mes[-1], len(do_mes))

    if faz_periodo and alvo_info:
        ini_a, fim_a, rot_a = alvo_info
        if len(disponiveis) < len(previsoes):
            print(f"Aviso: janela-alvo {rot_a} com {len(disponiveis)} de "
                  f"{len(previsoes)} previsões disponíveis.",
                  file=sys.stderr)
        executa([caminho(p) for p in disponiveis], rot_a,
                f"{rot_a} ({ini_a:%Y%m%d} a {fim_a:%Y%m%d})",
                disponiveis[-1], len(disponiveis))
    elif faz_periodo:
        executa([caminho(p) for p in disponiveis],
                f"{disponiveis[0]:%Y%m%d}-{disponiveis[-1]:%Y%m%d}",
                f"{disponiveis[0]:%Y%m%d} a {disponiveis[-1]:%Y%m%d}",
                disponiveis[-1], len(disponiveis))


if __name__ == "__main__":
    main()
