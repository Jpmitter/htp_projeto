"""Zonas críticas (cruzamento vedado): controle por JANELAS DE TEMPO, livre de deadlock.

Por que usar janelas de tempo em vez de um recurso SimPy bloqueante (`simpy.Resource`)?
- Em um recurso bloqueante, comboios em sentidos opostos ou sequências de zonas próximas podem
  travar esperando uns pelos outros (deadlock), além de impedir que comboios no MESMO sentido
  naveguem simultaneamente dentro da zona.
- Com janelas de tempo (`[t_in, t_out]`), comboios no mesmo sentido (`km_dir` igual) nunca conflitam,
  e entre sentidos opostos uma ordem TOTAL de prioridade decide quem passa primeiro e quem desacelera
  antes da zona (ou espera na entrada). Como a prioridade é estritamente total, nunca há ciclo de espera.

Regras normativas modeladas:
- Só há conflito entre comboios em sentidos OPOSTOS cujas janelas se sobrepõem (com folga `zona_margem_s`)
  E cujo cruzamento é vedado pela regra da zona:
  * zona com `Formacao_Vedada_Cruzamento = "Tipo Duplo-Tietê"` -> vedado se PELO MENOS UM dos dois é Duplo-Tietê;
  * zona sem formação específica (`None`, ex.: Canal de Bariri) -> vedado para qualquer par.
- Prioridade (menor tupla vence):
  1. comboio VAZIO tem prioridade sobre carregado;
  2. em empate, quem DESCE o rio (a favor da correnteza, Apêndice IV) tem prioridade;
  3. em empate, quem registrou/chega antes (`t_registro`) tem prioridade;
  4. desempate determinístico final pelo `comboio_id`.
- Quem perde o conflito empurra sua janela para depois do vencedor (`ajustar`) e, em `planejar_zona`
  (`simulacao.py`), calcula a redução de velocidade no trecho anterior (respeitando o piso `vel_min_nos`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .frota import Comboio
from .modelos import ZonaCriticaInfo
from .parametros import Parametros


def eh_duplo_tiete(comboio: Comboio, params: Parametros) -> bool:
    """Verifica se o comboio está enquadrado na vedação de cruzamento 'Tipo Duplo-Tietê' nas zonas críticas.

    Critério físico por largura/colunas (decisão N2 da auditoria): qualquer formação com pelo menos
    `params.duplo_tiete_linhas` colunas lado a lado (padrão >= 2, boca ~22 m) entra na vedação —
    cobrindo 2x1, 2x2, 2x3, 3x2 etc., enquanto comboios de 1 coluna (1x1, 1x2) passam sem vedação.
    """
    linhas = [l for l in comboio.linhas if l]
    return len(linhas) >= params.duplo_tiete_linhas


def prioridade(vazio: bool, sentido_rio: Optional[str], t_registro: float, comboio_id: str,
               politica: str = "vazio_descendo") -> tuple:
    """Constrói a tupla de prioridade comparável lexicograficamente (menor tupla = maior prioridade).

    Políticas suportadas (configurável em `Parametros.politica_zona_critica`):
    - `'vazio_descendo'` (padrão, Apêndice IV): vazio > descendo > t_registro > comboio_id;
    - `'descendo_primeiro'`: descendo > vazio > t_registro > comboio_id;
    - `'chegada'`: t_registro > comboio_id (FIFO/ETA puro, sem preferência de carga ou correnteza).
    """
    chave = (politica or "vazio_descendo").strip().lower()
    if chave == "vazio_descendo":
        return (0 if vazio else 1, 0 if sentido_rio == "descendo" else 1, t_registro, comboio_id)
    if chave == "descendo_primeiro":
        return (0 if sentido_rio == "descendo" else 1, 0 if vazio else 1, t_registro, comboio_id)
    if chave == "chegada":
        return (0, 0, t_registro, comboio_id)
    raise ValueError(f"Política de zona crítica desconhecida: {politica!r} "
                     "(opções: ['chegada', 'descendo_primeiro', 'vazio_descendo'])")


@dataclass
class Janela:
    """Intervalo de tempo `[t_in, t_out]` em que um comboio planeja ocupar (ou está ocupando) uma zona crítica."""
    comboio_id: str
    t_in: float
    t_out: float
    km_dir: int                 # +1 ou -1: sentido de variação do km; só sentidos opostos se cruzam
    prioridade: tuple           # tupla produzida por `prioridade(...)`
    duplo: bool                 # True se o comboio é Tipo Duplo-Tietê


@dataclass
class RegistroZona:
    """Agenda de janelas de uma zona crítica específica (uma instância por `zona_id` no `Contexto`)."""
    info: ZonaCriticaInfo
    janelas: list[Janela] = field(default_factory=list)

    def veda(self, duplo_a: bool, duplo_b: bool) -> bool:
        """Retorna True se a norma da zona proíbe o cruzamento entre dois comboios em sentidos opostos."""
        f = self.info.formacao_vedada
        if f is None:
            return True                                    # vale para todos (ex.: Canal de Bariri)
        if "duplo" in f.lower():
            return duplo_a or duplo_b
        return True                                        # formação não modelada: tratamento conservador

    def conflitos(self, j: Janela, margem: float, agora: float, extras: tuple = ()) -> list[Janela]:
        """Retorna todas as janelas que a janela candidata `j` NÃO pode atropelar.

        Uma janela `w` (já registrada em `self.janelas` OU prevista via `extras`, vindas de `previsao.py`)
        gera conflito com `j` quando TODAS as condições abaixo são verdadeiras:
        1. É de outro comboio e em sentido oposto (`w.km_dir != j.km_dir`, ambos diferentes de 0);
        2. A norma da zona veda o cruzamento desse par (`self.veda(j.duplo, w.duplo)`);
        3. Os intervalos `[t_in, t_out]` se sobrepõem considerando a folga `margem` nas duas pontas;
        4. `w` tem prioridade maior (`w.prioridade < j.prioridade`) OU o comboio `w` JÁ está dentro da zona
           (`w.t_in <= agora`) — ninguém pode "expulsar" quem já entrou no trecho restrito.
        """
        saida = []
        for w in list(self.janelas) + list(extras):
            if w.comboio_id == j.comboio_id or w.km_dir == 0 or j.km_dir == 0 or w.km_dir == j.km_dir:
                continue
            if not self.veda(j.duplo, w.duplo):
                continue
            if not (j.t_in < w.t_out + margem and w.t_in < j.t_out + margem):
                continue
            if w.prioridade < j.prioridade or w.t_in <= agora:
                saida.append(w)
        return saida

    def registrar(self, j: Janela) -> None:
        """Insere ou atualiza a janela de `j.comboio_id` na agenda (mantendo no máximo 1 janela ativa por comboio)."""
        self.janelas = [w for w in self.janelas if w.comboio_id != j.comboio_id] + [j]

    def ajustar(self, j: Janela, margem: float, agora: float, extras: tuple = ()) -> Janela:
        """Empurra a janela `j` para frente (preservando sua duração `dur`) até que não haja mais conflitos.

        Usa um `while True` porque deslocar `j` para depois de um comboio A pode fazê-la sobrepor um comboio B
        que vem logo atrás no sentido oposto; o laço repete até encontrar um espaço limpo.
        """
        dur = j.t_out - j.t_in
        while True:
            cs = self.conflitos(j, margem, agora, extras)
            if not cs:
                return j
            t_in = max(c.t_out for c in cs) + margem
            j = Janela(j.comboio_id, t_in, t_in + dur, j.km_dir, j.prioridade, j.duplo)
