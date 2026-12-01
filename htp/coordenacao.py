"""Coordenação por empresa (etapa 8): estado das viagens ativas, intenções de pareamento e busca de parceiro.

Ideia operacional:
Quando dois comboios da MESMA empresa navegam em sentidos opostos e ambos precisam desmembrar na
mesma estrutura (eclusa, ponte ou canal), os empurradores cooperam trocando o transporte das chatas:
- SEM coordenação: cada comboio faz `k` passagens carregando grupos + `(k - 1)` retornos escoteiros
  (vazios) = `2k - 1` passagens cada. Para dois Duplo-Tietê (`k = 2`), são 3 + 3 = 6 passagens.
- COM coordenação: o empurrador que voltaria vazio aproveita a viagem de volta para levar um grupo de
  chatas do parceiro, alternando sentidos (sobe, desce, sobe, desce). O total cai para `2 * max(kA, kB)`
  passagens — para dois Duplo-Tietê, cai de 6 para 4 passagens (economia de 2 eclusagens/travessias!).

Regra de decisão (janela W = `janela_coordenacao_s`):
- Se já existe um parceiro compatível esperando na estrutura -> pareiam na hora;
- Senão, consulta `eta_do_parceiro` (via `previsao.prever_chegadas`) para ver se algum parceiro compatível
  que também precisará desmembrar chegará em até `W` segundos;
- Se sim -> o primeiro comboio ("líder") posta uma `Intencao` e espera até o parceiro ("seguidor") chegar
  ou estourar a janela `W`. Se ninguém vem dentro de `W`, segue solo normalmente.

A execução física das passagens combinadas fica em `pareamento_previo` e `executar_par` em `htp/simulacao.py`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

import simpy

from .desmembramento import PlanoPassagens
from .frota import Comboio
from .rota import Rota, Segmento

if TYPE_CHECKING:
    from .simulacao import Contexto


@dataclass
class ViagemAtiva:
    """Retrato em tempo real de um comboio em movimento, usado por `previsao.py` para estimar ETAs.

    Fica guardado em `Coordenador.viagens` desde o início até o fim de `executar_rota`.
    """
    comboio: Comboio
    rota: Rota
    carregado: Optional[bool]
    idx: int = 0                         # índice do segmento que o comboio está executando agora
    comprometido: Optional[str] = None   # estrutura onde já decidiu seguir sozinho (não é mais parceiro possível)
    t_segmento: float = 0.0              # instante SimPy em que iniciou o segmento `idx` (para descontar tempo já navegado)
    nominais: dict = field(default_factory=dict)   # cache {idx_segmento: tempo_nominal_s} preenchido sob demanda


@dataclass
class Participante:
    """Dados de um dos dois comboios envolvidos em uma tentativa ou execução de pareamento."""
    comboio: Comboio
    seg: Segmento
    lado: str                         # lado por onde entra na estrutura ('montante' ou 'jusante')
    plano: PlanoPassagens
    carregado: Optional[bool]
    no_origem: Optional[str] = None   # ponto de espera reservado no lado de entrada


@dataclass
class Par:
    """Contrato de cooperação firmado entre dois comboios na mesma estrutura.

    Sincronização entre os dois processos SimPy (do `lider` e do `seguidor`):
    - O `lider` (quem chegou primeiro e esperou) é quem solicita a estrutura e executa `executar_par`;
    - Antes de começar as manobras, o `lider` faz `yield par.seguidor_pronto` para ter certeza de que
      o `seguidor` já chegou ao ponto de espera do lado oposto;
    - Enquanto `executar_par` roda, o processo do `seguidor` fica dormindo em `yield par.concluido`;
    - Ao final do reagrupamento dos dois comboios, o `lider` chama `par.concluido.succeed()`, liberando
      o `seguidor` para seguir viagem até o nó de saída da estrutura.
    """
    estrutura_id: str
    lider: Participante               # quem postou a intenção primeiro (executa o esquema combinado)
    seguidor: Participante            # quem chegou depois e fechou o par
    t_pareamento: float
    seguidor_pronto: simpy.Event
    concluido: simpy.Event
    t_inicio_execucao: float = 0.0
    tempo_camara_s: float = 0.0


@dataclass
class Intencao:
    """Registro de que um comboio (`part`) está aguardando parceiro na estrutura.

    O `lider` espera em `yield it.evento | env.timeout(...)` (um OR de eventos SimPy: vence o que
    acontecer primeiro — o parceiro chegar e disparar `it.evento.succeed(par)`, ou a janela W expirar).
    """
    part: Participante
    evento: simpy.Event               # dispara carregando o objeto `Par` quando o parceiro chega
    t_postada: float
    ativa: bool = True


class Coordenador:
    """Serviço central (1 por `Contexto`) que rastreia viagens ativas, intenções e pares formados.

    `escopo`: `'empresa'` (padrão — só comboios da mesma empresa cooperam) ou `'global'`
    (qualquer empresa pode cooperar — útil como benchmark teórico na análise de cenários).
    """

    def __init__(self, escopo: str = "empresa"):
        self.escopo = escopo
        self.viagens: dict[str, ViagemAtiva] = {}           # comboio_id -> ViagemAtiva
        self.intencoes: dict[str, list[Intencao]] = {}      # estrutura_id -> lista de intenções abertas
        self.pares: list[Par] = []                          # histórico de pares formados na simulação

    # -- ciclo de vida das viagens (alimenta o cálculo de ETA em `previsao.py`) -------------------
    def registrar_viagem(self, comboio: Comboio, rota: Rota, carregado: Optional[bool]) -> None:
        """Registra um comboio que começou a executar uma rota."""
        self.viagens[comboio.id] = ViagemAtiva(comboio, rota, carregado)

    def atualizar(self, comboio_id: str, idx: int, t: float = 0.0) -> None:
        """Atualiza o segmento atual e o instante de entrada nele sempre que o comboio avança na rota."""
        if comboio_id in self.viagens:
            self.viagens[comboio_id].idx = idx
            self.viagens[comboio_id].t_segmento = t

    def comprometer(self, comboio_id: str, estrutura_id: str) -> None:
        """Marca que o comboio já decidiu atravessar `estrutura_id` sozinho (outro comboio não deve esperá-lo)."""
        if comboio_id in self.viagens:
            self.viagens[comboio_id].comprometido = estrutura_id

    def encerrar(self, comboio_id: str) -> None:
        """Remove o comboio das viagens ativas ao concluir (ou abortar) a rota."""
        self.viagens.pop(comboio_id, None)

    # -- busca de parceiro ------------------------------------------------------------------------
    def _mesmo_escopo(self, emp_a: str, emp_b: str) -> bool:
        """No escopo `'global'`, empresas diferentes podem cooperar; em `'empresa'`, exige mesma empresa."""
        return self.escopo == "global" or emp_a == emp_b

    def _compativel(self, a: Participante, b_comboio: Comboio, b_lado: str) -> bool:
        """Dois comboios podem cooperar se estão no mesmo escopo, são distintos e chegam de LADOS OPOSTOS."""
        return self._mesmo_escopo(a.comboio.empresa, b_comboio.empresa) and a.comboio.id != b_comboio.id and a.lado != b_lado

    def parceiro_esperando(self, estrutura_id: str, part: Participante) -> Optional[Intencao]:
        """Procura uma intenção ativa na estrutura que seja compatível com `part`."""
        for it in self.intencoes.get(estrutura_id, []):
            if it.ativa and self._compativel(part, it.part.comboio, it.part.lado):
                return it
        return None

    def eta_do_parceiro(self, ctx: "Contexto", estrutura_id: str, part: Participante, janela_s: float) -> Optional[float]:
        """Retorna o menor ETA (em segundos a partir de agora) de um parceiro elegível dentro da janela `janela_s`.

        Um candidato vindo de `previsao.prever_chegadas` é elegível quando:
        - está no mesmo escopo (`_mesmo_escopo`) e ainda não está `comprometido` a passar sozinho nessa estrutura;
        - chega pelo lado OPOSTO ao de `part`;
        - NÃO cabe inteiro na estrutura (`not p.seg.limites.admite(v.rota.dim)`), ou seja, também vai desmembrar;
        - ainda não postou intenção nessa estrutura.
        Retorna `None` se ninguém atende dentro de `janela_s`.
        """
        from .eclusa import lado_do_no
        from .previsao import prever_chegadas
        melhor: Optional[float] = None
        for p in prever_chegadas(ctx, estrutura_id=estrutura_id, excluir=part.comboio.id, horizonte_s=janela_s,
                                 incluir_no_alvo=True):
            v = p.viagem
            if not self._mesmo_escopo(v.comboio.empresa, part.comboio.empresa) or v.comprometido == estrutura_id:
                continue
            if lado_do_no(ctx.grafo, p.seg.nos[0]) == part.lado or p.seg.limites.admite(v.rota.dim):
                continue                                   # mesmo sentido, ou ele passa inteiro (não desmembra)
            if any(it.part.comboio.id == v.comboio.id for it in self.intencoes.get(estrutura_id, [])):
                continue
            if melhor is None or p.eta_s < melhor:
                melhor = p.eta_s
        return melhor

    # -- intenções --------------------------------------------------------------------------------
    def postar(self, env: simpy.Environment, estrutura_id: str, part: Participante) -> Intencao:
        """Publica a intenção de `part` esperar parceiro em `estrutura_id` e cria o `simpy.Event` de espera."""
        it = Intencao(part, env.event(), env.now)
        self.intencoes.setdefault(estrutura_id, []).append(it)
        return it

    def retirar(self, estrutura_id: str, it: Intencao) -> None:
        """Desativa e remove uma intenção (quando o par é fechado ou quando o tempo W expira)."""
        it.ativa = False
        self.intencoes[estrutura_id] = [x for x in self.intencoes.get(estrutura_id, []) if x is not it]
