"""Modelos de dados do grafo (imutáveis). Só dados: nenhuma regra de simulação mora aqui.

Conceitos de Python usados neste módulo:
  - `@dataclass(frozen=True)`: cria automaticamente `__init__`, `__repr__` e `==`, e impede
    modificar atributos depois de instanciados (evita corromper dados do `.gpkg` durante a simulação).
  - `Optional[T]`: significa "tipo `T` ou `None`" (usado para campos vazios/omissos no `.gpkg`).
  - `tuple[...]` em vez de `list[...]`: garante imutabilidade também nas coleções.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class TipoSegmento(Enum):
    """Categorias possíveis de um trecho/estrutura da hidrovia (cada uma tem um handler em `simulacao.py`)."""
    NAVEGACAO = "navegacao"   # Águas abertas (rio/reservatório; pode pertencer a uma zona crítica)
    CANAL = "canal"           # Canal artificial (ex.: Bariri EST24, Pereira Barreto EST43)
    PONTE = "ponte"           # Transposição de ponte (passagem exclusiva, sem câmara)
    ECLUSA = "eclusa"         # Eclusa com 1 ou 2 câmaras físicas
    TERMINAL = "terminal"     # Terminal de carga/descarga com 1 ou mais berços (`Carregamento`)


@dataclass(frozen=True)
class Dimensoes:
    """Dimensões físicas (m) de uma formação permitida (do .gpkg) ou de um comboio real.

    [AUDITORIA - DIMENSÕES] Base numérica usada pelo roteador e pelo desmembramento.
    `calado_m=None` significa que a norma não fixa limite de calado (tratado como sem restrição).
    """
    comp_m: float
    boca_m: float
    calado_m: Optional[float] = None


@dataclass(frozen=True)
class Arco:
    """Representa uma linha da camada `trechos` do .gpkg (aresta do grafo não direcionado).

    `pmi` e `pjf` são apenas as duas pontas geométricas; o sentido real da correnteza vem
    de `sentido_correnteza` (gpkg v11) ou, como fallback em estruturas sem esse campo, da aba `Rios`.
    """
    nome: str
    pmi: str
    pjf: str
    rio_ramal: Optional[str]
    extensao_m: float                       # Comprimento do arco em metros (tempo = extensao_m / vel.ms)
    id_regra: str                           # ID_Regra_NPCF (gravado em todo evento de percurso)
    classe_npcf: Optional[str]              # Ex.: "Trecho Crítico"
    tipo_topologico: Optional[str]          # Ex.: "Câmara Eclusa", "Transposicao Ponte", "Canal Artificial"
    base_normativa: Optional[str]           # Ex.: Apêndice I, "Fora do Apêndice I" ou "Extrapolado..."
    extrapolado: bool                       # True quando Base_Normativa começa com "Extrapolado" (acessos de terminal)
    # [AUDITORIA] `formacoes` contém as ALTERNATIVAS reais do Apêndice I (vazio `()` em arcos fora do Apêndice I).
    formacoes: tuple[Dimensoes, ...]        # ALTERNATIVAS do Apêndice I: use isto para decidir desmembramento
    envelope: Dimensoes                     # Máximo isolado de cada dimensão (informativo; NÃO representa um comboio real)
    vel_max_nos: Optional[float]            # Limite normativo em nós (None = .gpkg não fixa -> usa velocidade do cenário)
    permite_cruzamento: Optional[bool]      # True = não restringe; False = vedado; None = omisso
    largura_max_subindo_m: Optional[float]  # Restrição adicional de boca subindo (ex.: Ponte BR-487 = 11 m)
    largura_limite_canal_m: Optional[float] # Informativo lido do .gpkg
    estrutura_id: Optional[str]             # ID da estrutura (ex.: "EST22") ou None se navegação aberta
    estrutura_nome: Optional[str]           # Nome legível da estrutura
    zona_critica_id: Optional[str]          # Ex.: "ZC06" ou None
    formacao_vedada_cruzamento: Optional[str]  # Ex.: "Tipo Duplo-Tietê"; None = vale para qualquer formação
    obs: Optional[str]
    sentido_correnteza: Optional[str] = None   # 'PMI->PJF' | 'PJF->PMI' | 'Bidirecional' | None (gpkg v11)


@dataclass(frozen=True)
class DadosCamara:
    """Dados físicos de uma câmara de eclusa lidos de `nos_pontos` (não guarda estado dinâmico de simulação).

    [AUDITORIA - CÂMARAS] `tempo_enchimento_min` (gpkg v11) alimenta diretamente `config_eclusas_padrao()`.
    Já `comp_util_m` e `larg_util_m` hoje são validados em `validacao.py`, mas NÃO substituem as
    `Formacoes_Permitidas` dos arcos (ponto previsto para revisar na auditoria, ex.: Porto Primavera).
    """
    id_camara: str
    nome: str
    rio: Optional[str]
    comp_total_m: Optional[float]
    comp_util_m: Optional[float]
    larg_util_m: Optional[float]
    calado_max_m: Optional[float]
    altura_mascara_m: Optional[float]
    desnivel_max_m: Optional[float]
    nivel_mont_min_m: Optional[float]
    nivel_mont_max_m: Optional[float]
    nivel_jus_min_m: Optional[float]
    nivel_jus_max_m: Optional[float]
    tempo_enchimento_min: Optional[float] = None  # Tempo real de enchimento/esvaziamento (min, gpkg v11)


@dataclass(frozen=True)
class No:
    """Representa um ponto da camada `nos_pontos` do .gpkg (vértice do grafo)."""
    nome: str
    tipo: Optional[str]                     # Entrada, Saida, Espera, Carregamento, Terminal, Eclusa, Integracao, Comum...
    referente: Optional[str]                # Nome da estrutura/local ao qual o ponto se refere
    estrutura_id: Optional[str]
    estado: Optional[str]                   # 'Operante' | 'Inoperante' | None (vazio nas pontes EST77/EST78)
    dist_origem_km: Optional[float]         # Quilometragem acumulada (usada em `sentido_km` e fallback de sentido)
    tipo_terminal: Optional[str]            # Granel | Areia | Cana | Turismo (só em terminais)
    camara: Optional[DadosCamara]           # Dados da câmara (preenchido só nos nós de eclusa)
    x: float                                # Coordenada X métrica (EPSG:31982)
    y: float                                # Coordenada Y métrica (EPSG:31982)
    direcao: Optional[str] = None           # 'Montante' | 'Jusante': lado da estrutura (NÃO é correnteza)
    zona_mj: Optional[str] = None           # 'TIETE' | 'PARANA' | None (gpkg v11)


@dataclass(frozen=True)
class Estrutura:
    """Agrupamento lógico de todos os arcos e nós que compartilham o mesmo `Estrutura_id`."""
    id: str
    nome: Optional[str]
    tipo: TipoSegmento
    arcos: tuple[str, ...]
    nos: tuple[str, ...]
    tipo_terminal: Optional[str]            # Cana | Turismo | Granel | Areia (só terminais)
    camaras: tuple[DadosCamara, ...]        # 1 ou 2 câmaras (só eclusas)


@dataclass(frozen=True)
class ZonaCriticaInfo:
    """Agrupamento dos arcos contíguos que formam uma zona crítica (cruzamento vedado)."""
    id: str                                 # ZC01..ZC10
    arcos: tuple[str, ...]
    extensao_m: float
    formacao_vedada: Optional[str]          # Ex.: "Tipo Duplo-Tietê"; None = vale para qualquer formação
