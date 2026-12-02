"""Planilha de entrada (`.xlsx`): interface entre o usuário e o simulador.

Princípio de projeto: TUDO que não vem do `.gpkg` (geometria, limites do Apêndice I, velocidades
normativas, tempos de enchimento das eclusas, nº de berços e estado operacional dos terminais)
é digitado na planilha Excel — nada de dado duplicado com o `.gpkg` e nada fixo no código.

Abas da planilha:
1. `Leia-me`: instruções resumidas de preenchimento e esquema geométrico das colunas de chatas;
2. `Parametros`: constantes globais e políticas operacionais da simulação (convertidas para s / nós);
3. `Terminais`: vazão (t/h) por berço de cada terminal operante (`n_bercos`, `tipo_terminal` e `estado`
   vêm exclusivamente do `.gpkg`);
4. `Trechos_Omissos`: arcos do gpkg sem `Formacoes_Permitidas` (Fora do Apêndice I), para preenchimento
   opcional — quando deixados em branco, NÃO bloqueiam a passagem do comboio;
5. `Embarcacoes`: catálogo de MODELOS físicos de empurrador e chata (dimensões, calados, capacidade_t,
   velocidades), reutilizáveis por qualquer empresa;
6. `Comboios`: frotas em lote por `prefixo` (sigla, ex.: `LDC`, `ADM`, `NR`, `CA`), `empresa`,
   `quantidade`, `empurrador_modelo` e `coluna_1..coluna_4` (fileiras longitudinais proa->popa lado a lado).
   Os agentes são instanciados e nomeados automaticamente: comboio `{prefixo}{i}`, empurrador
   `{prefixo}_E{i}` e chatas `{prefixo}{i}.1`, `{prefixo}{i}.2`, ...;
7. `Rios`: fallback de sentido (`km_crescente`) para estruturas onde `Sentido_Correnteza` do gpkg é nulo;
8. `Viagens`: agenda explícita de viagens (comboio, origem, destino, partida, carregado, volta, produto).

As eclusas NÃO têm aba própria desde o gpkg v11 porque seus tempos de enchimento/esvaziamento vêm
diretamente da coluna `Ecl_Tempo_Enchimento_min` do `.gpkg`.

Funções principais:
- `criar_planilha_modelo`: gera um `.xlsx` formatado com valores iniciais (placeholders) prontos para edição;
- `carregar_entrada`: lê, valida TODAS as abas (acumulando todos os erros antes de levantar `ErroEntrada`)
  e devolve um objeto `Entrada` SEM mutar o `Grafo` original (`entrada.aplicar_no_grafo(grafo)` devolve
  uma cópia isolada do grafo com `sentido_rios` e `trechos_omissos` aplicados).
"""
from __future__ import annotations

import unicodedata
import warnings
from dataclasses import dataclass, field
from typing import Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .carregador import Grafo
from .demanda import ItemDemanda
from .eclusa import ConfigEclusa, config_eclusas_padrao
from .estocastico import Distribuicao, PerfilEstocastico
from .frota import Chata, Comboio, Empurrador
from .frota_padrao import (CHATA_BOCA_M, CHATA_CALADO_VAZIA_M, CHATA_CAPACIDADE_T, CHATA_COMP_M,
                           CALADO_CARREGADA_PADRAO_M, EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M, EMPURRADOR_COMP_M)
from .limites import LimitesArco
from .modelos import Dimensoes, TipoSegmento
from .parametros import (KMH_PARA_NOS, OPCOES_ESCOPO_COORDENACAO, OPCOES_MODO_DESPACHO,
                         OPCOES_NIVEL_INICIAL_ECLUSA, OPCOES_POLITICA_BERCO_TERMINAL, OPCOES_POLITICA_ECLUSA,
                         OPCOES_POLITICA_TERMINAL, OPCOES_POLITICA_TRAVESSIA, OPCOES_POLITICA_ZONA_CRITICA,
                         Parametros)
from .terminal import ConfigTerminal, config_terminais_padrao


class ErroEntrada(Exception):
    """Exceção levantada quando há problemas na planilha de entrada (a mensagem lista todos, com aba e linha)."""


# Tabela de mapeamento entre a aba `Parametros` e a dataclass `Parametros`.
# Cada tupla é: (chave_na_planilha, campo_em_Parametros, fator_planilha_para_campo, unidade_exibida, descricao).
# Exemplo: `amarracao_espera_min` (min) * 60.0 -> `amarracao_espera_s` (segundos).
CAMPOS = [
    ("vel_carregado_nos", "vel_carregado_nos", 1.0, "nós", "Velocidade do comboio carregado onde o gpkg não fixa limite"),
    ("vel_vazio_nos", "vel_vazio_nos", 1.0, "nós", "Velocidade do comboio vazio onde o gpkg não fixa limite"),
    ("vel_ponte_carregado_nos", "vel_ponte_carregado_nos", 1.0, "nós", "Velocidade máxima sob pontes com comboio carregado (NPCF-TP: 2,91 nós)"),
    ("vel_ponte_vazio_nos", "vel_ponte_vazio_nos", 1.0, "nós", "Velocidade máxima sob pontes com comboio vazio/escoteiro (NPCF-TP: 3,88 nós)"),
    ("vel_max_margem_nos", "vel_max_margem_nos", 1.0, "nós", "Máximo na navegação a 150 m da margem (vale sempre)"),
    ("vel_min_nos", "vel_min_nos", 1.0, "nós", "Piso ao reduzir velocidade antes de zona crítica (etapa 7)"),
    ("eclusa_portao_montante_min", "eclusa_portao_montante_s", 60.0, "min", "Aproximação e fechamento do portão a montante (por câmara)"),
    ("eclusa_portao_jusante_min", "eclusa_portao_jusante_s", 60.0, "min", "Aproximação e fechamento do portão a jusante (por câmara)"),
    ("eclusa_amarracao_montante_min", "eclusa_amarracao_montante_s", 60.0, "min", "Amarração do comboio a montante (por câmara)"),
    ("eclusa_amarracao_jusante_min", "eclusa_amarracao_jusante_s", 60.0, "min", "Amarração do comboio a jusante (por câmara)"),
    ("amarracao_espera_min", "amarracao_espera_s", 60.0, "min", "Cada amarração em ponto de espera: deixar/pegar chatas (desmembramento) e comboio que espera na fila"),
    ("janela_coordenacao_min", "janela_coordenacao_s", 60.0, "min", "Janela W para troca de chatas entre comboios (etapa 8)"),
    ("custo_desmembramento_min", "custo_desmembramento_s", 60.0, "min", "Penalidade por trecho que exige desmembrar, só para escolher entre rotas alternativas"),
    ("duplo_tiete_linhas", "duplo_tiete_linhas", 1.0, "inteiro", "Tipo Duplo-Tietê (cruzamento vedado nas zonas críticas): nº mínimo de colunas lado a lado (2 veda 2x1, 2x2, 2x3...)"),
    ("zona_margem_min", "zona_margem_s", 60.0, "min", "Folga entre as janelas de comboios em sentidos opostos numa zona crítica"),
    ("janela_zona_critica_min", "janela_zona_s", 60.0, "min", "Janela de previsão nas zonas críticas: comboios que chegam à zona em até esse tempo entram na previsão (mesma função do ETA da coordenação)"),
    ("terminal_desamarrar_min", "terminal_desamarrar_s", 60.0, "min", "Terminal (etapa 9): desamarrar 1 barcaça no ponto de espera (placeholder)"),
    ("terminal_destampar_min", "terminal_destampar_s", 60.0, "min", "Terminal (etapa 9): destampar 1 barcaça no berço (placeholder)"),
    ("terminal_tampar_min", "terminal_tampar_s", 60.0, "min", "Terminal (etapa 9): tampar 1 barcaça no berço (placeholder)"),
    ("terminal_amarrar_comboio_min", "terminal_amarrar_comboio_s", 60.0, "min", "Terminal (etapa 9): amarrar o comboio completo no ponto de saída (placeholder)"),
    ("semente", "semente", 1.0, "inteiro", "Semente do gerador aleatório"),
    ("estocastico_ativo", "estocastico_ativo", 1.0, "sim/nao", "Ativa a amostragem estocástica (sim = sorteia distribuições; nao = modo determinístico para auditoria)"),
    ("eclusa_fator_enchimento", "eclusa_fator_enchimento", 1.0, "fator", "Fator sobre o tempo de enchimento/reposicionamento das eclusas (Ecl_Tempo_Enchimento_min do gpkg)"),
    ("eclusa_pipeline_escada_dupla", "eclusa_pipeline_escada_dupla", 1.0, "sim/nao", "Operação em pipeline nas eclusas de 2 câmaras (C5-P2 b2)"),
    ("fator_distancia_pe_eclusa", "fator_distancia_pe_eclusa", 1.0, "fator", "Fator multiplicativo sobre o comprimento dos arcos de aproximação/P.E. das eclusas (C5-P2)"),
    ("terminal_fator_vazao", "terminal_fator_vazao", 1.0, "fator", "Fator sobre a vazao_t_h dos terminais (usado quando o terminal não define distribuição própria)"),
    ("aquecimento_dias", "aquecimento_s", 86400.0, "dias", "Tempo de aquecimento (warm-up): eventos antes disso (fila inicial de partida simultânea) são excluídos dos KPIs; 0 = sem descarte"),
    ("partida_escalonada", "partida_escalonada", 1.0, "sim/nao", "Escalona a partida inicial dos comboios em t=0 ao longo de 1 ciclo na Demanda (evita fila artificial de criação simultânea; nao = todos em t=0)"),
    ("modo_despacho", "modo_despacho", 1.0, "opcao", "Modo de liberação da demanda mensal: mensal_lote | semanal | diario | estocastico_poisson"),
    ("coordenacao_ativa", "coordenacao_ativa", 1.0, "sim/nao", "Roda a coordenação de troca de chatas (etapa 8)"),
    ("escopo_coordenacao", "escopo_coordenacao", 1.0, "opcao", "Quem pode trocar chatas na coordenação: empresa (só mesma empresa) | global (qualquer empresa)"),
    ("politica_eclusa", "politica_eclusa", 1.0, "opcao", "Ordem de atendimento na fila de eclusas: fifo | mesmo_nivel | vazio_descendo | descendo_primeiro"),
    ("politica_travessia", "politica_travessia", 1.0, "opcao", "Ordem de atendimento na fila de pontes e canais: fifo | vazio_descendo | descendo_primeiro"),
    ("politica_terminal", "politica_terminal", 1.0, "opcao", "Ordem de atendimento na fila de terminais: fifo | descarregamento_primeiro | carregamento_primeiro"),
    ("eclusa_nivel_inicial", "eclusa_nivel_inicial", 1.0, "opcao", "Nível inicial das câmaras de eclusa em t=0: jusante | montante"),
    ("politica_zona_critica", "politica_zona_critica", 1.0, "opcao", "Prioridade nas zonas críticas: vazio_descendo (Apêndice IV) | descendo_primeiro | chegada"),
    ("politica_berco_terminal", "politica_berco_terminal", 1.0, "opcao", "Escolha de berço em terminais multi-berço: ordem | mais_proximo"),
]

# Mapa campo -> tupla de valores válidos para os parâmetros categóricos (`unidade == "opcao"`).
OPCOES_PARAM = {
    "escopo_coordenacao": OPCOES_ESCOPO_COORDENACAO,
    "politica_eclusa": OPCOES_POLITICA_ECLUSA,
    "politica_travessia": OPCOES_POLITICA_TRAVESSIA,
    "politica_terminal": OPCOES_POLITICA_TERMINAL,
    "eclusa_nivel_inicial": OPCOES_NIVEL_INICIAL_ECLUSA,
    "politica_zona_critica": OPCOES_POLITICA_ZONA_CRITICA,
    "politica_berco_terminal": OPCOES_POLITICA_BERCO_TERMINAL,
    "modo_despacho": OPCOES_MODO_DESPACHO,
}

# Parâmetros que aceitam amostragem estocástica na aba `Parametros` e seus placeholders triangulares (min, max).
# `valor` na planilha é usado como moda na distribuição triangular (ou valor determinístico quando `estocastico_ativo = nao`).
CAMPOS_ESTOCASTICOS: tuple[str, ...] = (
    "vel_carregado_nos",
    "vel_vazio_nos",
    "eclusa_fator_enchimento",
    "eclusa_portao_montante_min",
    "eclusa_portao_jusante_min",
    "eclusa_amarracao_montante_min",
    "eclusa_amarracao_jusante_min",
    "amarracao_espera_min",
    "terminal_fator_vazao",
    "terminal_desamarrar_min",
    "terminal_destampar_min",
    "terminal_tampar_min",
    "terminal_amarrar_comboio_min",
)
_CHAVES_POSITIVAS_EST = frozenset({"vel_carregado_nos", "vel_vazio_nos", "eclusa_fator_enchimento", "terminal_fator_vazao"})
_MAPA_CAMPO_FATOR: dict[str, tuple[str, float]] = {c[0]: (c[1], c[2]) for c in CAMPOS}
_MAPA_CAMPO_FATOR["vel_carregado_kmh"] = ("vel_carregado_nos", KMH_PARA_NOS)

DISTRIBUICOES_PLACEHOLDER: dict[str, tuple[str, float, float]] = {
    "vel_carregado_nos": ("triangular", 8.5 * KMH_PARA_NOS, 11.0 * KMH_PARA_NOS),
    "vel_vazio_nos": ("triangular", 7.0, 9.0),
    "eclusa_fator_enchimento": ("triangular", 0.90, 1.15),
    "eclusa_portao_montante_min": ("triangular", 4.0, 7.0),
    "eclusa_portao_jusante_min": ("triangular", 4.0, 7.0),
    "eclusa_amarracao_montante_min": ("triangular", 1.5, 3.5),
    "eclusa_amarracao_jusante_min": ("triangular", 1.5, 3.5),
    "amarracao_espera_min": ("triangular", 1.5, 3.5),
    "terminal_fator_vazao": ("triangular", 0.85, 1.10),
    "terminal_desamarrar_min": ("triangular", 1.5, 3.5),
    "terminal_destampar_min": ("triangular", 4.0, 7.0),
    "terminal_tampar_min": ("triangular", 4.0, 7.0),
    "terminal_amarrar_comboio_min": ("triangular", 1.5, 3.5),
}

# Cabeçalhos obrigatórios de cada aba (em `Viagens`, `produto` é opcional na leitura para retrocompatibilidade).
COL_PARAM = ["chave", "valor", "unidade", "descricao", "distribuicao", "parametro_1", "parametro_2"]
COL_TERM = ["estrutura_id", "nome", "vazao_t_h", "observacao"]
COL_OMISSOS = ["arco", "id_regra_npcf", "rio_ramal", "estrutura_id", "estrutura_nome", "base_normativa", "obs",
               "comp_max_m", "boca_max_m", "calado_max_m", "vel_max_nos"]
COL_EMB = ["tipo", "modelo_id", "comp_m", "boca_m", "calado_carregada_m", "calado_vazia_m", "capacidade_t",
           "vel_carregado_nos", "vel_vazio_nos", "observacao"]
COL_COMB = ["prefixo", "empresa", "quantidade", "empurrador_modelo", "coluna_1", "coluna_2", "coluna_3", "coluna_4"]
COL_RIOS = ["rio_ramal", "km_crescente", "observacao"]
COL_VIAG = ["viagem_id", "comboio_id", "origem", "destino", "partida_min", "carregado", "volta"]
COL_VIAG_MODELO = COL_VIAG + ["produto"]
COL_DEM = ["mes", "origem", "destino", "produto", "volume_t", "empresa", "observacao"]


@dataclass
class Viagem:
    """Uma linha validada da aba `Viagens`, já com nós de origem/destino resolvidos no grafo."""
    id: str
    comboio_id: str
    origem: str                    # código do nó resolvido no grafo (ex.: 'PT40')
    destino: str                   # código do nó resolvido no grafo (ex.: 'PT12')
    origem_texto: str              # texto original digitado na planilha (para exibição/auditoria)
    destino_texto: str
    partida_s: float               # instante de partida em segundos (convertido de `partida_min`)
    carregado: bool                # True -> carrega na origem e descarrega no destino; False -> navega vazio
    volta: bool                    # True -> após chegar ao destino, retorna vazio à origem
    produto: Optional[str] = None  # produto transportado na ida (opcional; preparado para matriz de demanda)


@dataclass
class Entrada:
    """Pacote completo retornado por `carregar_entrada()`: tudo que `rodar_entrada()` precisa."""
    parametros: Parametros
    eclusas: dict[str, ConfigEclusa]
    chatas: dict[str, Chata]
    empurradores: dict[str, Empurrador]
    comboios: dict[str, Comboio]
    viagens: list[Viagem]
    sentido_rios: dict[str, str] = field(default_factory=dict)
    terminais: dict[str, ConfigTerminal] = field(default_factory=dict)
    trechos_omissos: dict[str, LimitesArco] = field(default_factory=dict)
    modelos_chatas: dict[str, Chata] = field(default_factory=dict)
    modelos_empurradores: dict[str, Empurrador] = field(default_factory=dict)
    demanda: list[ItemDemanda] = field(default_factory=list)
    estocastico: PerfilEstocastico = field(default_factory=PerfilEstocastico)

    def aplicar_no_grafo(self, grafo: Grafo) -> Grafo:
        """Devolve uma cópia rasa isolada de `grafo` com `sentido_rios` e `trechos_omissos` aplicados,
        sem mutar o `grafo` original."""
        return grafo.com_overrides(self.sentido_rios, self.trechos_omissos)


# ------------------------------------------------------------------------------------------ utilitários de formatação
def _norm(s) -> str:
    """Normaliza texto para comparação tolerante: minúsculas, sem espaços nas pontas e sem acentos."""
    s = unicodedata.normalize("NFKD", str(s).strip().lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _cabecalho(ws, colunas):
    """Escreve a linha de cabeçalho estilizada (fundo azul, negrito branco, congelada no topo) em uma aba."""
    ws.append(colunas)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(horizontal="center")
    for i, nome in enumerate(colunas, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(14, len(nome) + 4)
    ws.freeze_panes = "A2"


def _estado_terminal(grafo: Grafo, eid: str) -> str:
    """Obtém o estado ('Operante' / 'Inoperante') do nó `Terminal` de uma estrutura de terminal."""
    est = grafo.estruturas[eid]
    no_t = next((grafo.nos[n] for n in est.nos if grafo.nos[n].tipo == "Terminal"), None)
    return (no_t.estado if no_t and no_t.estado else "Operante")


# ------------------------------------------------------------------------------------------ geração da planilha modelo
def criar_planilha_modelo(caminho: str, grafo: Grafo, params: Optional[Parametros] = None,
                          incluir_distribuicoes: bool = False) -> None:
    """Gera a planilha `.xlsx` com valores INICIAIS (placeholders, números puros sem fórmulas) para o usuário editar.

    `incluir_distribuicoes=True` preenche os placeholders triangulares na aba `Parametros`
    (mantendo `estocastico_ativo = nao` até o usuário ativar para rodar o modo estocástico).
    """
    p = params or Parametros()
    wb = Workbook()

    # Aba 1: Leia-me
    ws = wb.active
    ws.title = "Leia-me"
    for linha in [
        "Planilha de entrada do simulador da Hidrovia Tietê-Paraná.",
        "Tudo que NÃO está no gpkg (geometria, limites, velocidades da norma, tempos de enchimento das eclusas, nº de berços e estado dos terminais) é digitado aqui. Números, sem fórmulas.",
        "Parametros: valores comuns e políticas operacionais (unidade na coluna 'unidade'). Chave 'estocastico_ativo' (sim/nao) liga ou desliga a aleatoriedade (nao = modo determinístico para auditoria).",
        "            Use 'partida_escalonada' (sim/nao) para distribuir as partidas iniciais da Demanda em 1 ciclo sem criar fila artificial em t = 0.",
        "            Colunas distribuicao (fixo | triangular | uniforme), parametro_1 (mínimo) e parametro_2 (máximo) na mesma unidade de 'valor' (que atua como moda na triangular).",
        "Eclusas: os tempos de enchimento/esvaziamento vêm diretamente da coluna Ecl_Tempo_Enchimento_min do gpkg v11 (não há aba Eclusas).",
        "Terminais: vazao_t_h = taxa de carregamento/descarregamento por berço (t/h). O nº de berços (nós Carregamento), tipo_terminal e estado vêm exclusivamente do gpkg.",
        "           O valor inicial (500 t/h) é PLACEHOLDER: SUBSTITUA pela vazão real de cada terminal.",
        "Trechos_Omissos: trechos sem Formacoes_Permitidas no gpkg (Fora do Apêndice I). Preencha comp_max_m/boca_max_m/calado_max_m/vel_max_nos se desejar restringi-los;",
        "                 se deixados em branco, NÃO bloqueiam a passagem do comboio.",
        "Embarcacoes: catálogo de MODELOS físicos (tipo = chata ou empurrador; modelo_id livre, ex.: EMP_PADRAO, CHATA_TIETE). Reutilizáveis por qualquer empresa.",
        "Comboios: cria frotas em lote por prefixo (sigla da empresa, ex.: LDC, ADM, NR, CA), empresa, quantidade e empurrador_modelo.",
        "          Cada coluna_N é uma fileira LONGITUDINAL (proa -> popa, soma no COMPRIMENTO) separada por ';'; coluna_1..coluna_4 ficam LADO A LADO (somam na BOCA).",
        "          Exemplo Duplo-Tietê 2x2: coluna_1 = 'CHATA_TIETE;CHATA_TIETE', coluna_2 = 'CHATA_TIETE;CHATA_TIETE' -> [c1][c3] / [c2][c4] / [Emp].",
        "          Nomenclatura automática: prefixo='LDC', quantidade=3 gera comboios LDC1..LDC3, empurradores LDC_E1..LDC_E3 e chatas LDC1.1..LDC1.4, LDC2.1..LDC2.4, LDC3.1..LDC3.4.",
        "Rios: fallback de sentido quando Sentido_Correnteza do gpkg está vazio (eclusas). No gpkg v11 canais e pontes já vêm com Sentido_Correnteza.",
        "Viagens: agenda explícita para testes curtos (usada quando a aba Demanda está vazia). comboio_id = código gerado (ex.: LDC1).",
        "Demanda: matriz mensal em fluxo contínuo (mes 1..12, origem, destino, produto, volume_t, empresa opcional). Se preenchida, substitui Viagens gerando viagens cíclicas e parciais automaticamente.",
    ]:
        ws.append([linha])
    ws.column_dimensions["A"].width = 160

    # Aba 2: Parametros (converte segundos/nós internos de volta para min / km/h)
    ws = wb.create_sheet("Parametros")
    _cabecalho(ws, COL_PARAM)
    for chave, campo, fator, unidade, desc in CAMPOS:
        v = getattr(p, campo)
        if campo in ("coordenacao_ativa", "estocastico_ativo", "partida_escalonada", "eclusa_pipeline_escada_dupla"):
            v = "sim" if v else "nao"
        elif campo in OPCOES_PARAM:
            v = str(v)
        elif campo in ("semente", "duplo_tiete_linhas"):
            v = int(v)
        else:
            v = round(v / fator, 15)
        dist, p1, p2 = (DISTRIBUICOES_PLACEHOLDER.get(chave, (None, None, None))
                        if incluir_distribuicoes else (None, None, None))
        ws.append([chave, v, unidade, desc, dist, p1, p2])
    ws.column_dimensions["D"].width = 100

    # Aba 3: Terminais (apenas identificação + vazão; berços, tipo e estado vêm só do gpkg)
    ws = wb.create_sheet("Terminais")
    _cabecalho(ws, COL_TERM)
    cfg_t = config_terminais_padrao(grafo)
    for eid, c in cfg_t.items():
        e = grafo.estruturas[eid]
        ws.append([eid, e.nome, c.vazao_t_h, "placeholder — substituir pela vazão real"])
    ws.column_dimensions["B"].width = 36
    ws.column_dimensions["D"].width = 40

    # Aba 4: Trechos_Omissos (arcos sem Formacoes_Permitidas no gpkg; colunas numéricas começam vazias)
    ws = wb.create_sheet("Trechos_Omissos")
    _cabecalho(ws, COL_OMISSOS)
    for a in sorted((a for a in grafo.arcos.values() if not a.formacoes), key=lambda x: (x.id_regra, x.nome)):
        ws.append([a.nome, a.id_regra, a.rio_ramal, a.estrutura_id, a.estrutura_nome, a.base_normativa, a.obs,
                   None, None, None, None])
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["C"].width = 30
    ws.column_dimensions["E"].width = 30
    ws.column_dimensions["F"].width = 40
    ws.column_dimensions["G"].width = 45

    # Aba 5: Embarcacoes (catálogo de modelos reutilizáveis: 1 empurrador padrão + 1 chata padrão)
    ws = wb.create_sheet("Embarcacoes")
    _cabecalho(ws, COL_EMB)
    ws.append(["empurrador", "EMP_PADRAO", EMPURRADOR_COMP_M, EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M, None, None,
               None, None, "dimensões informadas pelo usuário"])
    ws.append(["chata", "CHATA_TIETE", CHATA_COMP_M, CHATA_BOCA_M, CALADO_CARREGADA_PADRAO_M,
               CHATA_CALADO_VAZIA_M, CHATA_CAPACIDADE_T, None, None,
               "calado carregada = 2,7 m; capacidade = 1500 t (placeholder)"])
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["J"].width = 56

    # Aba 6: Comboios (lotes por sigla/prefixo + empresa + quantidade; exemplo mínimo: 1 comboio LDC1)
    ws = wb.create_sheet("Comboios")
    _cabecalho(ws, COL_COMB)
    ws.append(["LDC", "LDC", 1, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    ws.column_dimensions["D"].width = 20
    ws.column_dimensions["E"].width = 28
    ws.column_dimensions["F"].width = 28

    # Aba 7: Rios (fallback de sentido do km por rio/reservatório)
    ws = wb.create_sheet("Rios")
    _cabecalho(ws, COL_RIOS)
    for rio in sorted({a.rio_ramal for a in grafo.arcos.values() if a.rio_ramal}):
        if rio == "Reservatório Ilha Solteira":
            ws.append([rio, "subindo", "fallback em estruturas; nos canais e pontes vale Sentido_Correnteza do gpkg"])
        elif rio == "Rio Piracicaba":
            ws.append([rio, "subindo", "afluente do Tietê: o km cresce subindo o rio"])
        else:
            ws.append([rio, "descendo", "Tietê e tramo sul do Paraná: o km cresce com o rio descendo"])
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["C"].width = 72

    # Aba 8: Viagens (exemplo mínimo: São Simão -> Pederneiras com o comboio LDC1)
    ws = wb.create_sheet("Viagens")
    _cabecalho(ws, COL_VIAG_MODELO)
    ws.append(["V1", "LDC1", "Terminal LDC Sao Simao", "Terminal LDC Pederneiras", 0, "sim", "nao", "Granel"])
    ws.column_dimensions["C"].width = 30
    ws.column_dimensions["D"].width = 30

    # Aba 9: Demanda (vazia no modelo mínimo; preencha para rodar em modo demanda mensal contínua)
    ws = wb.create_sheet("Demanda")
    _cabecalho(ws, COL_DEM)
    ws.column_dimensions["B"].width = 36
    ws.column_dimensions["C"].width = 36
    ws.column_dimensions["D"].width = 18
    ws.column_dimensions["G"].width = 36
    wb.save(caminho)


def preencher_aba_demanda(caminho: str, linhas: list[dict]) -> None:
    """Grava `linhas` (chaves de `COL_DEM`) na aba `Demanda` de uma planilha existente (cria a aba se não existir)."""
    wb = load_workbook(caminho)
    if "Demanda" in wb.sheetnames:
        ws = wb["Demanda"]
        if ws.max_row >= 2:
            ws.delete_rows(2, ws.max_row)
    else:
        ws = wb.create_sheet("Demanda")
        _cabecalho(ws, COL_DEM)
    for d in linhas:
        ws.append([d.get(col) for col in COL_DEM])
    wb.save(caminho)


def preencher_distribuicoes_padrao(caminho: str, ativar: Optional[bool] = None) -> None:
    """Preenche os placeholders triangulares (`DISTRIBUICOES_PLACEHOLDER`) na aba `Parametros`.

    Opcionalmente liga ou desliga `estocastico_ativo` quando `ativar` é `True`/`False`.
    """
    wb = load_workbook(caminho)
    ws = wb["Parametros"]
    cab = [c.value for c in ws[1]]
    i_ch = cab.index("chave")
    i_val = cab.index("valor")
    i_dist = cab.index("distribuicao")
    i_p1 = cab.index("parametro_1")
    i_p2 = cab.index("parametro_2")
    for row in ws.iter_rows(min_row=2):
        ch = str(row[i_ch].value or "").strip()
        if ativar is not None and ch == "estocastico_ativo":
            row[i_val].value = "sim" if ativar else "nao"
        elif ch in DISTRIBUICOES_PLACEHOLDER:
            dist, p1, p2 = DISTRIBUICOES_PLACEHOLDER[ch]
            row[i_dist].value = dist
            row[i_p1].value = p1
            row[i_p2].value = p2
    wb.save(caminho)


# ------------------------------------------------------------------------------------------ helpers de leitura/validação
def _linhas(wb, aba: str, colunas: list[str], erros: list[str]) -> list[tuple[int, dict]]:
    """Lê todas as linhas não vazias de uma aba como pares `(numero_linha_excel, dicionario_coluna_valor)`.

    Se a aba ou alguma coluna obrigatória faltar, apenas anota em `erros` e retorna lista vazia,
    permitindo continuar validando as outras abas para devolver todos os problemas de uma só vez.
    """
    if aba not in wb.sheetnames:
        erros.append(f"falta a aba '{aba}'")
        return []
    ws = wb[aba]
    cab = [c.value for c in ws[1]]
    faltam = [c for c in colunas if c not in cab]
    if faltam:
        erros.append(f"aba {aba}: faltam as colunas {faltam}")
        return []
    saida = []
    for n, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        d = dict(zip(cab, row))
        if all(v is None or str(v).strip() == "" for v in d.values()):
            continue
        saida.append((n, d))
    return saida


def _num(d, col, aba, n, erros, obrigatorio=True, minimo=0.0) -> Optional[float]:
    """Extrai e valida um número da coluna `col` (aceita vírgula ou ponto decimal)."""
    v = d.get(col)
    if v is None or str(v).strip() == "":
        if obrigatorio:
            erros.append(f"aba {aba}, linha {n}: '{col}' vazio")
        return None
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        erros.append(f"aba {aba}, linha {n}: '{col}' não é número ({v!r})")
        return None
    if x < minimo:
        erros.append(f"aba {aba}, linha {n}: '{col}' menor que {minimo} ({x})")
        return None
    return x


def _sim_nao(v, aba, n, col, erros) -> Optional[bool]:
    """Interpreta campos booleanos digitados pelo usuário (`sim`/`nao`, `s`/`n`, `true`/`false`, `1`/`0`)."""
    t = _norm(v) if v is not None else ""
    if t in ("sim", "s", "true", "1"):
        return True
    if t in ("nao", "n", "false", "0"):
        return False
    erros.append(f"aba {aba}, linha {n}: '{col}' deve ser sim ou nao ({v!r})")
    return None


def _opcao(v, aba, n, col, opcoes: tuple[str, ...], erros) -> Optional[str]:
    """Valida um campo categórico contra o conjunto `opcoes` (normalizando caixa e acentos)."""
    t = _norm(v) if v is not None else ""
    if t in opcoes:
        return t
    erros.append(f"aba {aba}, linha {n}: '{col}' deve ser um de {', '.join(opcoes)} ({v!r})")
    return None


def _resolver_no(grafo: Grafo, texto, aba: str, n: int, erros: list[str]) -> Optional[str]:
    """Resolve `origem`/`destino` da aba `Viagens` para um código de nó do grafo.

    Aceita tanto o código exato de qualquer nó (`'PT40'`, `'PNA10'`) quanto o nome completo de um
    terminal (comparação sem acento e sem diferenciar maiúsculas/minúsculas).
    """
    t = str(texto).strip() if texto is not None else ""
    if t in grafo.nos:
        return t
    achados = [e for e in grafo.estruturas.values() if e.nome and _norm(e.nome) == _norm(t)
               and e.tipo is TipoSegmento.TERMINAL]
    if len(achados) == 1:
        return next(x for x in achados[0].nos if grafo.nos[x].tipo == "Terminal")
    erros.append(f"aba {aba}, linha {n}: não achei o terminal/nó {t!r}" if not achados else
                 f"aba {aba}, linha {n}: {t!r} é ambíguo")
    return None


def _ler_distribuicao(d: dict, aba: str, n: int, val_planilha: Optional[float], fator: float,
                      minimo: float, erros: list[str], permitir: bool = True,
                      chave_nome: str = "") -> Optional[Distribuicao]:
    """Lê e valida as colunas `distribuicao`, `parametro_1` (mínimo) e `parametro_2` (máximo)."""
    dist_raw, p1_raw, p2_raw = d.get("distribuicao"), d.get("parametro_1"), d.get("parametro_2")
    dist_str = _norm(dist_raw) if dist_raw not in (None, "") else ""
    tem_p1 = p1_raw not in (None, "") and str(p1_raw).strip() != ""
    tem_p2 = p2_raw not in (None, "") and str(p2_raw).strip() != ""
    if not dist_str and not tem_p1 and not tem_p2:
        return None
    if dist_str in ("", "fixo"):
        if tem_p1 or tem_p2:
            erros.append(f"aba {aba}, linha {n}: 'parametro_1'/'parametro_2' preenchidos com "
                         f"'distribuicao' {dist_raw!r} (informe triangular ou uniforme)")
        return None
    if not permitir:
        erros.append(f"aba {aba}, linha {n}: parâmetro {chave_nome!r} não aceita distribuição estocástica")
        return None
    if dist_str not in ("triangular", "uniforme"):
        erros.append(f"aba {aba}, linha {n}: 'distribuicao' deve ser fixo, triangular ou uniforme ({dist_raw!r})")
        return None
    p1 = _num(d, "parametro_1", aba, n, erros, obrigatorio=True, minimo=minimo)
    p2 = _num(d, "parametro_2", aba, n, erros, obrigatorio=True, minimo=minimo)
    if p1 is None or p2 is None:
        return None
    if p1 > p2:
        erros.append(f"aba {aba}, linha {n}: 'parametro_1' ({p1:g}) maior que 'parametro_2' ({p2:g})")
        return None
    if dist_str == "triangular" and val_planilha is not None and not (p1 - 1e-12 <= val_planilha <= p2 + 1e-12):
        erros.append(f"aba {aba}, linha {n}: na distribuição triangular o valor ({val_planilha:g}) "
                     f"deve estar entre parametro_1 ({p1:g}) e parametro_2 ({p2:g})")
        return None
    moda = val_planilha if val_planilha is not None else 0.5 * (p1 + p2)
    return Distribuicao(dist_str, p1 * fator, moda * fator, p2 * fator)


# ------------------------------------------------------------------------------------------ leitura principal
def carregar_entrada(caminho: str, grafo: Grafo) -> Entrada:
    """Lê e valida a planilha `.xlsx` contra o `grafo` carregado do `.gpkg`.

    Acumula todos os erros encontrados em `erros` e, se houver qualquer problema, levanta uma única
    `ErroEntrada` listando tudo. Não muta o `grafo` recebido: use `entrada.aplicar_no_grafo(grafo)`
    (já chamado automaticamente dentro de `rodar_entrada()`).
    """
    wb = load_workbook(caminho, data_only=True)
    erros: list[str] = []

    # 1. Parametros + distribuições estocásticas
    linhas_param: list[tuple[int, dict]] = []
    valores = {}
    for n, d in _linhas(wb, "Parametros", COL_PARAM, erros):
        linhas_param.append((n, d))
        valores[str(d["chave"]).strip()] = (n, d.get("valor"))
    # Retrocompatibilidade com planilhas antigas que usavam `amarracao_desmembramento_min` ou `vel_carregado_kmh`.
    if "amarracao_espera_min" not in valores and "amarracao_desmembramento_min" in valores:     # nome antigo
        valores["amarracao_espera_min"] = valores["amarracao_desmembramento_min"]
    if "vel_carregado_nos" not in valores and "vel_carregado_kmh" in valores:
        n_leg, v_leg = valores["vel_carregado_kmh"]
        try:
            valores["vel_carregado_nos"] = (n_leg, float(str(v_leg).replace(",", ".")) * KMH_PARA_NOS)
        except (TypeError, ValueError):
            valores["vel_carregado_nos"] = (n_leg, v_leg)
    campos = {}
    for chave, campo, fator, _, _ in CAMPOS:
        if chave not in valores:
            warnings.warn(f"aba Parametros: falta a chave '{chave}'; usando o valor padrão "
                          f"({getattr(Parametros(), campo)}). Acrescente a linha na planilha para controlá-lo.")
            continue
        n, v = valores[chave]
        if campo in ("coordenacao_ativa", "estocastico_ativo", "partida_escalonada", "eclusa_pipeline_escada_dupla"):
            b = _sim_nao(v, "Parametros", n, chave, erros)
            if b is not None:
                campos[campo] = b
        elif campo in OPCOES_PARAM:
            op = _opcao(v, "Parametros", n, chave, OPCOES_PARAM[campo], erros)
            if op is not None:
                campos[campo] = op
        elif campo in ("semente", "duplo_tiete_linhas"):
            x = _num({"valor": v}, "valor", "Parametros", n, erros)
            if x is not None:
                campos[campo] = int(x)
        else:
            x = _num({"valor": v}, "valor", "Parametros", n, erros)
            if x is not None:
                campos[campo] = x * fator
    params = Parametros(**campos)                         # chaves ausentes ficam com o padrão (com aviso)

    perfil_est = PerfilEstocastico()
    for n, d in linhas_param:
        ch = str(d["chave"]).strip()
        permitir = ch in CAMPOS_ESTOCASTICOS or ch == "vel_carregado_kmh"
        campo, fator = _MAPA_CAMPO_FATOR.get(ch, (ch, 1.0))
        val_pl = (campos[campo] / fator) if (permitir and campo in campos) else None
        min_lim = 0.01 if (ch in _CHAVES_POSITIVAS_EST or ch == "vel_carregado_kmh") else 0.0
        dist = _ler_distribuicao(d, "Parametros", n, val_pl, fator, min_lim, erros,
                                 permitir=permitir, chave_nome=ch)
        if dist is not None:
            perfil_est.parametros[campo] = dist

    # 2. Eclusas: tempos vêm diretamente do gpkg (`Ecl_Tempo_Enchimento_min`); nível inicial vem de `Parametros`
    eclusas = config_eclusas_padrao(grafo, nivel_inicial=params.eclusa_nivel_inicial)

    # 3. Terminais (exige vazão para todos os terminais operantes do gpkg; berços/tipo/estado vêm só do gpkg)
    terminais: dict[str, ConfigTerminal] = {}
    terms_gpkg = grafo.terminais()
    for n, d in _linhas(wb, "Terminais", COL_TERM, erros):
        eid = str(d["estrutura_id"]).strip()
        if eid not in terms_gpkg:
            erros.append(f"aba Terminais, linha {n}: {eid!r} não é um terminal do gpkg")
            continue
        vazao = _num(d, "vazao_t_h", "Terminais", n, erros, minimo=0.01)
        if vazao is not None:
            terminais[eid] = ConfigTerminal(eid, vazao)
        dist_t = _ler_distribuicao(d, "Terminais", n, vazao, 1.0, 0.01, erros)
        if dist_t is not None:
            perfil_est.vazao_terminais[eid] = dist_t
    if "Terminais" in wb.sheetnames:
        for eid, e in terms_gpkg.items():
            if _estado_terminal(grafo, eid) != "Inoperante" and eid not in terminais and not any(eid in x for x in erros):
                erros.append(f"aba Terminais: falta o terminal operante {eid} ({e.nome})")

    # 4. Trechos_Omissos (opcional preencher; linhas vazias nos campos numéricos NÃO bloqueiam passagem)
    trechos_omissos: dict[str, LimitesArco] = {}
    if "Trechos_Omissos" in wb.sheetnames:
        for n, d in _linhas(wb, "Trechos_Omissos", COL_OMISSOS, erros):
            nome = str(d["arco"]).strip()
            if nome not in grafo.arcos:
                erros.append(f"aba Trechos_Omissos, linha {n}: arco {nome!r} não existe no gpkg")
                continue
            comp = _num(d, "comp_max_m", "Trechos_Omissos", n, erros, obrigatorio=False, minimo=0.01)
            boca = _num(d, "boca_max_m", "Trechos_Omissos", n, erros, obrigatorio=False, minimo=0.01)
            cal = _num(d, "calado_max_m", "Trechos_Omissos", n, erros, obrigatorio=False, minimo=0.01)
            vel = _num(d, "vel_max_nos", "Trechos_Omissos", n, erros, obrigatorio=False, minimo=0.01)
            if (comp is None) != (boca is None):
                erros.append(f"aba Trechos_Omissos, linha {n}: preencha 'comp_max_m' e 'boca_max_m' juntos (ou deixe ambos vazios)")
                continue
            if comp is not None or vel is not None:
                a = grafo.arcos[nome]
                forms = (Dimensoes(comp, boca, cal),) if comp is not None else ()
                trechos_omissos[nome] = LimitesArco(
                    id_regra=a.id_regra, formacoes_permitidas=forms, vel_max_nos=vel,
                    extrapolado=a.extrapolado, calado_nulo_assumido=(cal is None),
                    formacao_omissa=not forms,
                    bases_normativas=(a.base_normativa,) if a.base_normativa else (), arcos=(nome,),
                )

    # 5. Embarcacoes (catálogo de modelos reutilizáveis de empurradores e chatas)
    modelos_chatas: dict[str, Chata] = {}
    modelos_empurradores: dict[str, Empurrador] = {}
    col_emb = COL_EMB
    if "Embarcacoes" in wb.sheetnames:
        cab_emb = {str(c.value).strip() for c in next(wb["Embarcacoes"].iter_rows(min_row=1, max_row=1)) if c.value is not None}
        if "vel_carregado_nos" not in cab_emb and "vel_carregado_kmh" in cab_emb:
            col_emb = [c if c != "vel_carregado_nos" else "vel_carregado_kmh" for c in COL_EMB]
    for n, d in _linhas(wb, "Embarcacoes", col_emb, erros):
        tipo = _norm(d["tipo"]) if d.get("tipo") is not None else ""
        ident = str(d.get("modelo_id") or "").strip()
        if not ident:
            erros.append(f"aba Embarcacoes, linha {n}: 'modelo_id' vazio")
            continue
        if ident in modelos_chatas or ident in modelos_empurradores:
            erros.append(f"aba Embarcacoes, linha {n}: modelo_id repetido {ident!r}")
            continue
        comp = _num(d, "comp_m", "Embarcacoes", n, erros, minimo=0.01)
        boca = _num(d, "boca_m", "Embarcacoes", n, erros, minimo=0.01)
        cal = _num(d, "calado_carregada_m", "Embarcacoes", n, erros, minimo=0.01)
        vaz = _num(d, "calado_vazia_m", "Embarcacoes", n, erros, obrigatorio=False)
        cap = _num(d, "capacidade_t", "Embarcacoes", n, erros, obrigatorio=(tipo == "chata"), minimo=0.01)
        if "vel_carregado_nos" in d:
            vc_nos = _num(d, "vel_carregado_nos", "Embarcacoes", n, erros, obrigatorio=False)
        else:
            vc_kmh = _num(d, "vel_carregado_kmh", "Embarcacoes", n, erros, obrigatorio=False)
            vc_nos = None if vc_kmh is None else vc_kmh * KMH_PARA_NOS
        vv = _num(d, "vel_vazio_nos", "Embarcacoes", n, erros, obrigatorio=False)
        if None in (comp, boca, cal):
            continue
        if tipo == "chata":
            if cap is None:
                continue
            modelos_chatas[ident] = Chata(ident, "", comp, boca, cal, calado_vazio_m=vaz, capacidade_t=cap)
        elif tipo == "empurrador":
            modelos_empurradores[ident] = Empurrador(
                ident, "", comp, boca_m=boca, calado_m=cal,
                vel_carregado_nos=vc_nos, vel_vazio_nos=vv,
            )
        else:
            erros.append(f"aba Embarcacoes, linha {n}: tipo deve ser chata ou empurrador ({d['tipo']!r})")

    # 6. Comboios (expande cada linha em `quantidade` comboios: `{prefixo}{i}`, empurrador `{prefixo}_E{i}`,
    #    chatas `{prefixo}{i}.1`, `{prefixo}{i}.2`, ...)
    chatas: dict[str, Chata] = {}
    empurradores: dict[str, Empurrador] = {}
    comboios: dict[str, Comboio] = {}
    for n, d in _linhas(wb, "Comboios", COL_COMB, erros):
        prefixo = str(d.get("prefixo") or "").strip()
        empresa = str(d.get("empresa") or "").strip()
        emp_mod = str(d.get("empurrador_modelo") or "").strip()
        qtd_f = _num(d, "quantidade", "Comboios", n, erros, minimo=1.0)
        ok = True
        if not prefixo:
            erros.append(f"aba Comboios, linha {n}: 'prefixo' vazio")
            ok = False
        if not empresa:
            erros.append(f"aba Comboios, linha {n}: 'empresa' vazio")
            ok = False
        if qtd_f is None:
            ok = False
        elif abs(qtd_f - round(qtd_f)) > 1e-9:
            erros.append(f"aba Comboios, linha {n}: 'quantidade' deve ser inteiro ({qtd_f})")
            ok = False
        if emp_mod not in modelos_empurradores:
            erros.append(f"aba Comboios, linha {n}: empurrador_modelo {emp_mod!r} não existe na aba Embarcacoes")
            ok = False

        # Lê as colunas longitudinais (coluna_1..coluna_4), cada uma contendo modelos de chata separados por ';'
        colunas_modelos: list[list[str]] = []
        for col in ("coluna_1", "coluna_2", "coluna_3", "coluna_4"):
            if d.get(col) in (None, ""):
                continue
            mods = []
            for ch_mod in str(d[col]).split(";"):
                ch_mod = ch_mod.strip()
                if not ch_mod:
                    continue
                if ch_mod not in modelos_chatas:
                    erros.append(f"aba Comboios, linha {n}: chata modelo {ch_mod!r} não existe na aba Embarcacoes")
                    ok = False
                else:
                    mods.append(ch_mod)
            if mods:
                colunas_modelos.append(mods)
        if not colunas_modelos:
            erros.append(f"aba Comboios, linha {n}: lote {prefixo!r} sem chatas")
            ok = False
        if not ok:
            continue

        qtd = int(round(qtd_f))
        m_emp = modelos_empurradores[emp_mod]
        for i in range(1, qtd + 1):
            cid = f"{prefixo}{i}"
            if cid in comboios:
                erros.append(f"aba Comboios, linha {n}: comboio repetido {cid!r} (use prefixos distintos por linha)")
                break
            eid_inst = f"{prefixo}_E{i}"
            emp_inst = Empurrador(
                id=eid_inst, empresa=empresa, comp_m=m_emp.comp_m, max_chatas=m_emp.max_chatas,
                boca_m=m_emp.boca_m, calado_m=m_emp.calado_m,
                vel_carregado_nos=m_emp.vel_carregado_nos, vel_vazio_nos=m_emp.vel_vazio_nos,
            )
            empurradores[eid_inst] = emp_inst
            linhas_inst: list[list[Chata]] = []
            seq = 0
            for mods in colunas_modelos:
                linha_inst: list[Chata] = []
                for ch_mod in mods:
                    seq += 1
                    m_ch = modelos_chatas[ch_mod]
                    ch_id = f"{cid}.{seq}"
                    ch_inst = Chata(
                        id=ch_id, empresa=empresa, comp_m=m_ch.comp_m, boca_m=m_ch.boca_m,
                        calado_m=m_ch.calado_m, calado_vazio_m=m_ch.calado_vazio_m,
                        capacidade_t=m_ch.capacidade_t,
                    )
                    chatas[ch_id] = ch_inst
                    linha_inst.append(ch_inst)
                linhas_inst.append(linha_inst)
            comboios[cid] = Comboio(cid, emp_inst, linhas_inst)

    # 7. Rios (fallback de sentido por rio/reservatório)
    sentido_rios: dict[str, str] = {}
    rios_do_gpkg = {a.rio_ramal for a in grafo.arcos.values() if a.rio_ramal}
    for n, d in _linhas(wb, "Rios", COL_RIOS, erros):
        rio, regra = str(d["rio_ramal"]).strip(), _norm(d.get("km_crescente") or "")
        if rio not in rios_do_gpkg:
            erros.append(f"aba Rios, linha {n}: rio/reservatório {rio!r} não existe no gpkg")
        elif regra not in ("descendo", "subindo", "indefinido"):
            erros.append(f"aba Rios, linha {n}: km_crescente deve ser descendo, subindo ou indefinido ({d.get('km_crescente')!r})")
        elif regra != "indefinido":
            sentido_rios[rio] = regra

    # 8. Viagens (resolve nomes de terminais/nós e converte partida_min -> segundos)
    viagens: list[Viagem] = []
    for n, d in _linhas(wb, "Viagens", COL_VIAG, erros):
        cid = str(d["comboio_id"]).strip()
        if cid not in comboios:
            erros.append(f"aba Viagens, linha {n}: comboio {cid!r} não existe na aba Comboios")
        o = _resolver_no(grafo, d["origem"], "Viagens", n, erros)
        de = _resolver_no(grafo, d["destino"], "Viagens", n, erros)
        t = _num(d, "partida_min", "Viagens", n, erros)
        car = _sim_nao(d["carregado"], "Viagens", n, "carregado", erros)
        vol = _sim_nao(d["volta"], "Viagens", n, "volta", erros)
        prod_raw = d.get("produto")
        prod = None if prod_raw is None or str(prod_raw).strip() == "" else str(prod_raw).strip()
        if cid in comboios and None not in (o, de, t, car, vol):
            viagens.append(Viagem(str(d["viagem_id"]).strip(), cid, o, de, str(d["origem"]), str(d["destino"]),
                                  t * 60, car, vol, produto=prod))

    # 9. Demanda (opcional — se preenchida, `rodar_entrada()` roda viagens cíclicas em fluxo contínuo)
    demanda: list[ItemDemanda] = []
    empresas_frota = {c.empresa for c in comboios.values()}
    if "Demanda" in wb.sheetnames:
        for n, d in _linhas(wb, "Demanda", COL_DEM[:5], erros):
            mes_f = _num(d, "mes", "Demanda", n, erros, minimo=1.0)
            o = _resolver_no(grafo, d.get("origem"), "Demanda", n, erros)
            de = _resolver_no(grafo, d.get("destino"), "Demanda", n, erros)
            prod = str(d.get("produto") or "").strip()
            if not prod:
                erros.append(f"aba Demanda, linha {n}: 'produto' vazio")
            vol = _num(d, "volume_t", "Demanda", n, erros, minimo=0.0)
            emp_raw = d.get("empresa")
            emp = None if emp_raw is None or str(emp_raw).strip() == "" else str(emp_raw).strip()
            if emp is not None and empresas_frota and emp not in empresas_frota:
                erros.append(f"aba Demanda, linha {n}: empresa {emp!r} não possui comboios na aba Comboios")
            mes_ok = False
            if mes_f is not None:
                if abs(mes_f - round(mes_f)) > 1e-9 or not (1 <= int(round(mes_f)) <= 12):
                    erros.append(f"aba Demanda, linha {n}: 'mes' deve ser inteiro entre 1 e 12 ({mes_f})")
                else:
                    mes_ok = True
            if mes_ok and None not in (o, de, vol) and prod and (emp is None or emp in empresas_frota):
                demanda.append(ItemDemanda(
                    mes=int(round(mes_f)), origem=o, destino=de,
                    origem_texto=str(d["origem"]), destino_texto=str(d["destino"]),
                    produto=prod, volume_t=vol, empresa=emp,
                ))

    if erros:
        raise ErroEntrada("Problemas na planilha de entrada:\n  - " + "\n  - ".join(erros))
    return Entrada(
        params, eclusas, chatas, empurradores, comboios, viagens,
        sentido_rios, terminais, trechos_omissos, modelos_chatas, modelos_empurradores, demanda, perfil_est,
    )
