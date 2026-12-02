"""Parâmetros globais de cenário (nada disto vem do .gpkg).

Todos os valores aqui são defaults/placeholders editáveis pelo usuário na aba `Parametros`
de `dados/entrada_simulacao.xlsx`. Internamente o simulador trabalha SEMPRE em SEGUNDOS (`*_s`)
e NÓS (`*_nos`); a conversão de minutos e km/h ocorre na leitura da planilha (`entrada.py`).
"""
from dataclasses import dataclass

# Fator exato: 1 nó náutico = 1,852 km/h => 1 km/h = (1 / 1,852) nós.
NOS_PARA_KMH = 1.852
KMH_PARA_NOS = 1 / NOS_PARA_KMH

# Opções válidas para os parâmetros categóricos (validados na leitura da aba `Parametros`).
OPCOES_POLITICA_ECLUSA = ("fifo", "mesmo_nivel", "vazio_descendo", "descendo_primeiro")
OPCOES_POLITICA_TRAVESSIA = ("fifo", "vazio_descendo", "descendo_primeiro")
OPCOES_POLITICA_TERMINAL = ("fifo", "descarregamento_primeiro", "carregamento_primeiro")
OPCOES_ESCOPO_COORDENACAO = ("empresa", "global")
OPCOES_NIVEL_INICIAL_ECLUSA = ("jusante", "montante")
OPCOES_POLITICA_ZONA_CRITICA = ("vazio_descendo", "descendo_primeiro", "chegada")
OPCOES_POLITICA_BERCO_TERMINAL = ("ordem", "mais_proximo")
OPCOES_MODO_DESPACHO = ("mensal_lote", "semanal", "diario", "estocastico_poisson")


@dataclass
class Parametros:
    # --- Coordenação por empresa / global (etapa 8) ---
    janela_coordenacao_s: float = 30 * 60      # W: se o parceiro chega em até W segundos, aguarda para trocar chatas (padrão 30 min após C7)
    coordenacao_ativa: bool = True             # Permite rodar o mesmo cenário A/B (com e sem coordenação)
    escopo_coordenacao: str = "empresa"        # 'empresa' (só mesma empresa) | 'global' (qualquer empresa)

    # --- Políticas operacionais configuráveis (planilha Parametros) ---
    politica_eclusa: str = "fifo"              # 'fifo' | 'mesmo_nivel' | 'vazio_descendo' | 'descendo_primeiro'
    politica_travessia: str = "fifo"           # 'fifo' | 'vazio_descendo' | 'descendo_primeiro' (pontes e canais)
    politica_terminal: str = "fifo"            # 'fifo' | 'descarregamento_primeiro' | 'carregamento_primeiro'
    eclusa_nivel_inicial: str = "jusante"      # 'jusante' | 'montante' (nível inicial das câmaras em t = 0)
    politica_zona_critica: str = "vazio_descendo"  # 'vazio_descendo' | 'descendo_primeiro' | 'chegada'
    politica_berco_terminal: str = "ordem"     # 'ordem' | 'mais_proximo' (escolha de berço em terminais multi-berço)

    # --- Navegação, roteamento e semente ---
    vel_min_nos: float = 2.0                   # Piso de velocidade ao desacelerar antes de uma zona crítica
    semente: int = 1                           # Semente de `Contexto.rng` (reprodutibilidade na análise estocástica)
    estocastico_ativo: bool = False            # Chave liga/desliga: False = determinístico (auditoria); True = sorteia distribuições
    aquecimento_s: float = 0.0                 # Tempo de aquecimento (warm-up): eventos antes disso NÃO entram nos KPIs (0 = sem descarte)
    partida_escalonada: bool = False           # Padrão realista: False (todos disponíveis em t = 0); True opcionalmente distribui t = 0 em 1 ciclo
    modo_despacho: str = "mensal_lote"         # 'mensal_lote' | 'semanal' | 'diario' | 'estocastico_poisson' (C1)
    eclusa_fator_enchimento: float = 1.0       # Fator multiplicativo nominal sobre `Ecl_Tempo_Enchimento_min` do gpkg
    terminal_fator_vazao: float = 1.0          # Fator multiplicativo nominal sobre `vazao_t_h` dos terminais
    custo_desmembramento_s: float = 0.0        # Penalidade no Dijkstra por arco que exige desmembrar (só desempata rotas)
    vel_carregado_nos: float = 10.0 * KMH_PARA_NOS   # 10 km/h = 10/1,852 ≈ 5,3996 nós (onde o .gpkg não fixa limite)
    vel_vazio_nos: float = 8.0                       # 8,0 nós (onde o .gpkg não fixa limite)
    vel_ponte_carregado_nos: float = 2.91            # Teto normativo sob pontes quando carregado (NPCF-TP)
    vel_ponte_vazio_nos: float = 3.88                # Teto normativo sob pontes quando vazio / escoteiro (NPCF-TP)

    # --- Eclusagem e amarrações (etapas 5 e 6) ---
    # Nota: enchimento/esvaziamento agora vem direto do .gpkg v11 (`Ecl_Tempo_Enchimento_min`).
    # Os 4 tempos abaixo são comuns a todas as eclusas e multiplicados por `n_camaras`:
    eclusa_portao_montante_s: float = 5 * 60   # Aproximação e fechamento do portão a montante
    eclusa_portao_jusante_s: float = 5 * 60    # Aproximação e fechamento do portão a jusante
    eclusa_amarracao_montante_s: float = 2 * 60
    eclusa_amarracao_jusante_s: float = 2 * 60
    amarracao_espera_s: float = 2 * 60         # Cada amarração em ponto de espera (desmembramento ou espera na fila)
    eclusa_pipeline_escada_dupla: bool = False # C5-P2 (b2): operação em pipeline nas eclusas de 2 câmaras (ex.: EST36)
    fator_distancia_pe_eclusa: float = 1.0     # C5-P2: fator multiplicativo sobre os arcos de aproximação/P.E. das eclusas

    # --- Zonas críticas (etapa 7) ---
    # Critério físico por colunas lado a lado (`zonas.py`): >= `duplo_tiete_linhas` (padrão 2) aciona vedação.
    duplo_tiete_linhas: int = 2                # Nº mínimo de colunas lado a lado para vedar cruzamento (2x1, 2x2, 3x2...)
    duplo_tiete_chatas_por_linha: int = 2      # Atributo legado mantido apenas por retrocompatibilidade de API
    zona_margem_s: float = 0.0                 # Folga de segurança entre janelas de comboios em sentidos opostos
    janela_zona_s: float = 50 * 60             # Horizonte de previsão (`previsao.py`) nas zonas críticas
    vel_max_margem_nos: float = 10.0           # Teto global (navegação a 150 m da margem; aplicado em todo arco)

    # --- Terminais (etapa 9; placeholders editáveis na aba Parametros) ---
    terminal_desamarrar_s: float = 2 * 60          # Desamarrar 1 barcaça no ponto de espera
    terminal_destampar_s: float = 5 * 60           # Destampar 1 barcaça no berço
    terminal_tampar_s: float = 5 * 60              # Tampar 1 barcaça no berço
    terminal_amarrar_comboio_s: float = 2 * 60     # Amarrar o comboio completo no ponto de saída
