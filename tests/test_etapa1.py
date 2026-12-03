"""Etapa 1: carregador do grafo e validações, conferidos no gpkg v7 real."""
import pytest

from htp import ErroGrafo, carregar_grafo, validar
from htp import validacao as v
from htp.modelos import Dimensoes, TipoSegmento


def test_validacao_sem_erros(relatorio):
    assert relatorio.ok, relatorio.erros


def test_contagens_basicas(grafo):
    assert len(grafo.arcos) == 882
    assert len(grafo.nos) == 540
    assert grafo.g.number_of_edges() == 882          # sem arcos paralelos nem laços
    assert v.componentes_conexos(grafo) == 1


def test_sem_pontas_inexistentes(grafo):
    assert all(a.pmi in grafo.nos and a.pjf in grafo.nos for a in grafo.arcos.values())


def test_regras_e_formacoes_preenchidas(grafo):
    assert v.arcos_sem_regra(grafo) == []
    # Na v11, 10 arcos fora do Apêndice I (R001 e R081) vêm sem Formacoes_Permitidas por rastreabilidade
    assert len(v.arcos_sem_formacao(grafo)) == 10
    assert {grafo.arcos[n].id_regra for n in v.arcos_sem_formacao(grafo)} == {"R001", "R081"}


def test_terminais(grafo):
    assert v.terminais_por_tipo(grafo) == {"Cana": 2, "Turismo": 1, "Granel": 14, "Areia": 28}
    assert len(grafo.terminais()) == 45


def test_eclusas(grafo):
    nos = grafo.nos_de_eclusa()
    assert len(nos) == 88
    assert len({n.camara.id_camara for n in nos}) == 10
    assert v.nos_eclusa_sem_dados(grafo) == []
    assert all(n.camara.desnivel_max_m is not None for n in nos)
    # Nova Avanhandava e Três Irmãos têm 2 câmaras
    n_camaras = sorted(len(e.camaras) for e in grafo.estruturas.values() if e.tipo is TipoSegmento.ECLUSA)
    assert n_camaras == [1, 1, 1, 1, 1, 1, 2, 2]


def test_estruturas(grafo):
    assert len(grafo.estruturas) == 77
    assert v.estruturas_inexistentes(grafo) == []
    tipos = {}
    for e in grafo.estruturas.values():
        tipos[e.tipo] = tipos.get(e.tipo, 0) + 1
    assert tipos == {TipoSegmento.TERMINAL: 45, TipoSegmento.PONTE: 22, TipoSegmento.ECLUSA: 8,
                     TipoSegmento.CANAL: 2}


def test_zonas_criticas(grafo):
    assert sorted(grafo.zonas_criticas) == [f"ZC{i:02d}" for i in range(1, 11)]
    assert v.zonas_nao_contiguas(grafo) == []
    assert grafo.zonas_criticas["ZC08"].formacao_vedada == "Tipo Duplo-Tietê"
    assert grafo.zonas_criticas["ZC01"].formacao_vedada == "Tipo Duplo-Tietê"


def test_arcos_calado_baixo(grafo):
    """Informativo: na v11 os arcos de R001 têm calado omisso (não 1,5 m), então há 0 arcos < 2,7 m."""
    assert len(grafo.arcos_calado_baixo) == 0


def test_limiar_de_calado_e_parametro(caminho_gpkg):
    g = carregar_grafo(caminho_gpkg, limiar_calado_baixo_m=3.0)
    assert len(g.arcos_calado_baixo) > 0


def test_conversoes_de_tipos(grafo):
    a = grafo.arcos["TR_PPSJ4_PCM8"]
    assert isinstance(a.envelope.comp_m, float) and isinstance(a.extensao_m, float)
    assert a.formacoes and a.envelope.calado_m == 2.7
    assert a.sentido_correnteza == "PMI->PJF"
    # Arco fora do Apêndice I (R001) fica com formacoes vazias (não bloqueia por padrão)
    omisso = grafo.arcos["TR_PCM1_PI21"]
    assert omisso.formacoes == () and omisso.sentido_correnteza == "PMI->PJF"
    assert grafo.limites("TR_PCM1_PI21").formacao_omissa is True


def test_arcos_de_terminal_sao_extrapolados(grafo):
    assert sum(a.extrapolado for a in grafo.arcos.values()) == 386


def test_calado_nulo_nas_pontes_ficou_none(grafo):
    nulos = [a for a in grafo.arcos.values() if a.envelope.calado_m is None]
    assert len(nulos) == 31
    assert {"EST77", "EST78"} <= {a.estrutura_id for a in nulos}
    assert all(f.calado_m is None for a in nulos for f in a.formacoes)   # None = não restringe


def test_estado_vazio_so_nas_pontes_e_inoperantes(grafo):
    vazios = [n for n in grafo.nos.values() if n.estado is None]
    assert len(vazios) == 8 and {n.estrutura_id for n in vazios} == {"EST77", "EST78"}
    # 30 nós Inoperante na v7 original; reclassificações no gpkg v11 (apenas LDC operante em São Simão e Pederneiras) elevaram para 81
    assert sum(n.estado == "Inoperante" for n in grafo.nos.values()) == 81
    assert grafo.nos["PCM23"].estado == "Operante" and grafo.nos["PCJ23"].estado == "Operante"


def test_permite_cruzamento_zero_nos_canais_e_zc08(grafo):
    """Na v11 nenhum arco tem Permite_Cruzamento=0 (127 têm True; restante None); canais são exclusivos na simulação."""
    assert sum(a.permite_cruzamento is False for a in grafo.arcos.values()) == 0
    assert sum(a.permite_cruzamento is True for a in grafo.arcos.values()) == 127


def test_passo_critico_e_so_informativo(grafo):
    # vale Classe_NPCF; 13 arcos têm 'Passo Critico' sem serem 'Trecho Crítico'
    assert len(v.passo_critico_sem_classe_critica(grafo)) == 13


def test_arco_entre_funciona_nas_duas_ordens(grafo):
    a = grafo.arcos["TR_PCM1_PI21"]
    assert grafo.arco_entre(a.pmi, a.pjf) is grafo.arco_entre(a.pjf, a.pmi) is a


def test_crs(grafo):
    assert "31982" in grafo.crs


def test_erro_em_gpkg_com_nome_duplicado(tmp_path, caminho_gpkg):
    import geopandas as gpd
    t = gpd.read_file(caminho_gpkg, layer="trechos")
    n = gpd.read_file(caminho_gpkg, layer="nos_pontos")
    t.loc[1, "Nome"] = t.loc[0, "Nome"]
    destino = tmp_path / "ruim.gpkg"
    t.to_file(destino, layer="trechos", driver="GPKG")
    n.to_file(destino, layer="nos_pontos", driver="GPKG")
    with pytest.raises(ErroGrafo):
        carregar_grafo(str(destino))
