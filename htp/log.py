"""Log cronológico de eventos da simulação: base de auditoria normativa e cálculo de KPIs.

Todo evento registra `(t, comboio_id, empresa, tipo, local, **detalhes)`.
Eventos de percurso incluem sempre `id_regra_npcf`, `base_normativa`, `velocidade_assumida`
e `formacao_omissa` para auditoria completa do comportamento normativo.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .frota import Comboio


@dataclass
class Evento:
    """Registro individual de uma ocorrência no instante `t` (segundos de simulação)."""
    t: float                  # Relógio SimPy (s)
    comboio_id: str
    empresa: str
    tipo: str                 # percurso_arco, autorizado, inicio_eclusagem, fim_operacao_terminal, ...
    local: str                # Nó, arco, estrutura_id ou zona_critica_id
    detalhes: dict = field(default_factory=dict)


class LogEventos:
    """Lista ordenada de eventos com utilitários de filtragem, exportação (DataFrame/CSV) e KPIs."""

    def __init__(self):
        self.eventos: list[Evento] = []

    def registrar(self, t: float, comboio: Comboio, tipo: str, local: str, **detalhes) -> None:
        self.eventos.append(Evento(t, comboio.id, comboio.empresa, tipo, local, detalhes))

    def do_tipo(self, tipo: str) -> list[Evento]:
        return [e for e in self.eventos if e.tipo == tipo]

    def para_dataframe(self):
        """Converte todos os eventos para um `pandas.DataFrame` (cada chave de `detalhes` vira coluna)."""
        import pandas as pd
        linhas = [{"t": e.t, "comboio_id": e.comboio_id, "empresa": e.empresa, "tipo": e.tipo, "local": e.local,
                   **e.detalhes} for e in self.eventos]
        return pd.DataFrame(linhas)

    def para_csv(self, caminho: str) -> None:
        """Exporta o log completo para CSV UTF-8 com BOM (abre acentos corretamente no Excel)."""
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.para_dataframe().to_csv(caminho, index=False, encoding="utf-8-sig")

    def kpis(self, horizonte_s: Optional[float] = None, n_bercos: Optional[dict[str, int]] = None) -> dict:
        """Calcula todos os KPIs da simulação (delega para `htp/kpis.py`)."""
        from .kpis import calcular_kpis
        return calcular_kpis(self, horizonte_s=horizonte_s, n_bercos=n_bercos)
