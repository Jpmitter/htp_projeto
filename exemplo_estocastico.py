"""Exemplo rápido da modelagem estocástica (liga/desliga + comparação A/B Monte Carlo).

Demonstra duas garantias principais:
1. Chave `estocastico_ativo = nao` (ou `estocastico=False`): volta 100% ao modo determinístico para auditoria,
   mesmo com todas as distribuições triangulares preenchidas na aba `Parametros`;
2. `comparar_ab_replicacoes(..., n_replicacoes=5)`: compara SEM vs COM coordenação com Números Aleatórios
   Comuns (mesmas sementes em A e B), devolvendo média, desvio-padrão e IC 95% e exportando para Excel.
"""
import re
from pathlib import Path

from openpyxl import load_workbook

from htp import (carregar_entrada, carregar_grafo, comparar_ab_replicacoes, criar_planilha_modelo,
                 exportar_replicacoes_xlsx, preencher_aba_demanda, rodar_entrada)
from htp.frota_padrao import (CALADO_CARREGADA_PADRAO_M, CHATA_BOCA_M, CHATA_CALADO_VAZIA_M, CHATA_COMP_M,
                              EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M, EMPURRADOR_COMP_M)


def _gpkg_mais_recente(pasta="dados") -> str:
    achados = sorted(Path(pasta).glob("Hidrovia_Tiete_Parana_preenchido_v*.gpkg"),
                     key=lambda p: int(re.search(r"_v(\d+)\.gpkg$", p.name).group(1)))
    return str(achados[-1])


if __name__ == "__main__":
    grafo = carregar_grafo(_gpkg_mais_recente())
    Path("saidas").mkdir(exist_ok=True)
    xlsx = "saidas/entrada_estocastico_exemplo.xlsx"
    criar_planilha_modelo(xlsx, grafo, incluir_distribuicoes=True)
    wb = load_workbook(xlsx)
    ws_e = wb["Embarcacoes"]
    ws_e.delete_rows(2, ws_e.max_row)
    ws_e.append(["empurrador", "EMP_PADRAO", EMPURRADOR_COMP_M, EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M,
                 None, None, None, None, "empurrador padrão"])
    ws_e.append(["chata", "CHATA_1500", CHATA_COMP_M, CHATA_BOCA_M, CALADO_CARREGADA_PADRAO_M,
                 CHATA_CALADO_VAZIA_M, 1500.0, None, None, "barcaça 1.500 t"])
    ws_c = wb["Comboios"]
    ws_c.delete_rows(2, ws_c.max_row)
    ws_c.append(["LDC_A", "LDC", 4, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500", None, None])
    wb["Viagens"].delete_rows(2, wb["Viagens"].max_row)
    wb.save(xlsx)
    preencher_aba_demanda(xlsx, [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 48000.0, "empresa": "LDC", "observacao": "4 comboios x 2 viagens",
    }])

    ent = carregar_entrada(xlsx, grafo)
    k_det = rodar_entrada(grafo, ent, estocastico=False).kpis()
    k_est = rodar_entrada(grafo, ent, estocastico=True).kpis()
    print("=== 1. AUDITORIA (estocastico=False) vs ESTOCÁSTICO (semente=1) ===")
    print(f"  Determinístico (auditoria): {k_det['geral']['tempo_total_h']:.2f} h | "
          f"{k_det['coordenacao']['total_eclusagens']} eclusagens")
    print(f"  Estocástico (semente=1):    {k_est['geral']['tempo_total_h']:.2f} h | "
          f"{k_est['coordenacao']['total_eclusagens']} eclusagens")

    ab = comparar_ab_replicacoes(grafo, ent, n_replicacoes=5, semente_inicial=1)
    print("\n=== 2. COMPARAÇÃO A/B — 5 REPLICAÇÕES MONTE CARLO (média ± IC 95%) ===")
    for met in ("tempo_total_h", "tempo_ciclo_medio_h", "total_eclusagens", "fila_total_h"):
        s0 = ab["sem_coordenacao"]["estatisticas"][met]
        s1 = ab["com_coordenacao"]["estatisticas"][met]
        print(f"  {met:<22}: SEM {s0['media']:7.2f} ± {s0['ic95_meia_largura']:5.2f} | "
              f"COM {s1['media']:7.2f} ± {s1['ic95_meia_largura']:5.2f}")

    d = ab["estatisticas_delta"]
    print(f"\n  Economia média COM coordenação: {d['eclusagens_economizadas']['media']:.2f} eclusagens | "
          f"fila reduzida {d['fila_total_economizada_h']['media']:.2f} ± "
          f"{d['fila_total_economizada_h']['ic95_meia_largura']:.2f} h")

    arq_saida = "saidas/estocastico_ab_replicacoes.xlsx"
    exportar_replicacoes_xlsx(ab, arq_saida)
    print(f"\nExportado: {arq_saida}")
