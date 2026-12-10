#!/usr/bin/env bash
# ============================================================================
# junta_figuras.sh — une 2 ou mais figuras num painel de linhas x colunas
# usando o ImageMagick (montage). Funciona com o ImageMagick 6 ("montage")
# e com o 7 ("magick montage").
#
# Uso:
#   ./junta_figuras.sh [opções] -o painel.png fig1.png fig2.png [fig3.png ...]
#
# Opções:
#   -o ARQ     arquivo de saída (obrigatório; .png, .jpg, .pdf...)
#   -c N       número de colunas (padrão: ceil(sqrt(nº de figuras)))
#   -l N       número de linhas  (padrão: o necessário para caber todas)
#   -e PX      espaço entre as figuras, em pixels (padrão: 10)
#   -w PX      largura de cada figura no painel (padrão: tamanho original
#              da maior figura; as menores são centralizadas, sem ampliar)
#   -r         escreve o nome de cada arquivo (sem extensão) abaixo da figura
#   -t TEXTO   título no topo do painel
#   -f COR     cor de fundo (padrão: white)
#   -d DPI     resolução gravada na saída (padrão: 150)
#   -h         mostra esta ajuda
#
# Exemplos:
#   # 4 meses do RF previsto em 2 colunas (2 linhas automáticas)
#   ./junta_figuras.sh -c 2 -o painel.png RF.PREV.MEDIA.2026{09,10,11,12}.png
#
#   # 6 figuras em 3 colunas x 2 linhas, com nomes e título
#   ./junta_figuras.sh -c 3 -l 2 -r -t "RF médio SON 2026" -o son.png *.png
#
#   # todas as figuras de uma pasta, 4 por linha, reduzidas a 800 px
#   ./junta_figuras.sh -c 4 -w 800 -o todas.png figuras/*.png
# ============================================================================

set -euo pipefail

uso() { sed -n '2,33p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

saida="" colunas="" linhas="" espaco=10 largura="" rotulos=0
titulo="" fundo="white" dpi=150

while getopts "o:c:l:e:w:rt:f:d:h" opt; do
    case $opt in
        o) saida=$OPTARG ;;
        c) colunas=$OPTARG ;;
        l) linhas=$OPTARG ;;
        e) espaco=$OPTARG ;;
        w) largura=$OPTARG ;;
        r) rotulos=1 ;;
        t) titulo=$OPTARG ;;
        f) fundo=$OPTARG ;;
        d) dpi=$OPTARG ;;
        h) uso 0 ;;
        *) uso 1 ;;
    esac
done
shift $((OPTIND - 1))
figuras=("$@")
n=${#figuras[@]}

# ------------------------------------------------------------ conferências
[[ -n $saida ]] || { echo "Erro: informe a saída com -o." >&2; uso 1; }
(( n >= 2 )) || { echo "Erro: informe 2 ou mais figuras (recebi $n)." >&2; exit 1; }
for f in "${figuras[@]}"; do
    [[ -f $f ]] || { echo "Erro: figura não encontrada: $f" >&2; exit 1; }
done
for v in "$colunas" "$linhas" "$espaco" "$largura" "$dpi"; do
    [[ -z $v || $v =~ ^[0-9]+$ ]] || { echo "Erro: valor numérico inválido: $v" >&2; exit 1; }
done

# ImageMagick 7 ("magick montage") ou 6 ("montage")
if command -v magick >/dev/null 2>&1; then
    MONTAGE=(magick montage); IDENTIFY=(magick identify)
elif command -v montage >/dev/null 2>&1; then
    MONTAGE=(montage); IDENTIFY=(identify)
else
    echo "Erro: ImageMagick não encontrado (montage/magick)." >&2
    echo "  Instale (ex.: conda install -c conda-forge imagemagick) ou carregue o módulo." >&2
    exit 1
fi

# ------------------------------------------------------------ grade
if [[ -z $colunas && -z $linhas ]]; then
    colunas=$(awk -v n="$n" 'BEGIN{c=int(sqrt(n)); if (c*c<n) c++; print c}')
fi
if [[ -z $colunas ]]; then
    colunas=$(( (n + linhas - 1) / linhas ))
fi
if [[ -z $linhas ]]; then
    linhas=$(( (n + colunas - 1) / colunas ))
fi
(( colunas >= 1 && linhas >= 1 )) || { echo "Erro: linhas/colunas devem ser >= 1." >&2; exit 1; }
if (( colunas * linhas < n )); then
    echo "Erro: ${linhas}x${colunas} = $((colunas * linhas)) células para $n figuras." >&2
    exit 1
fi

# Tamanho de cada célula: a maior figura (ou -w, mantendo a proporção).
if [[ -n $largura ]]; then
    geometria="${largura}x+${espaco}+${espaco}"
else
    maior=$("${IDENTIFY[@]}" -format '%w %h\n' "${figuras[@]}" \
            | awk '$1>w{w=$1} $2>h{h=$2} END{print w "x" h}')
    geometria="${maior}>+${espaco}+${espaco}"   # ">" = nunca amplia
fi

# ------------------------------------------------------------ montagem
args=(-tile "${colunas}x${linhas}" -geometry "$geometria"
      -background "$fundo" -gravity center -density "$dpi")
if (( rotulos )); then
    args+=(-label '%t' -pointsize 18)
fi
if [[ -n $titulo ]]; then
    args+=(-title "$titulo" -pointsize 24)
fi

"${MONTAGE[@]}" "${args[@]}" "${figuras[@]}" "$saida"

echo "Painel ${linhas}x${colunas} com $n figura(s): $saida"
