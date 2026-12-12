"""Carga do questionário preenchido e status das respostas (confirmada / validar / estimado)."""

import json

import pytest
from sqlalchemy import select

from app.knowledge import carga, service
from app.models import AuditLog, KnowledgeAnswer, Role
from tests.conftest import criar_usuario, sys_session

# Dados sintéticos: respostas reais de clientes ficam fora do repositório.
DADOS = {
    "fonte": "teste",
    "cidade": {"nome": "Brasília", "uf": "DF"},
    "especialista": {
        "esp.semana.indice_dia": {"valor": [{"dia": "ter", "indice_semana_legislativa": 100,
                                             "indice_semana_sem_sessao": 75}], "status": "validar"},
        "esp.semana.legislativa_fonte": {"valor": "pauta do Plenário", "status": "validar",
                                         "observacao": "coberta pela coleta automática do Congresso"},
        "esp.comp.seguir": {"valor": ["data a mais de 60 dias"]},
    },
    "dono": {
        "dono.lim.variacao": {"valor": 15, "status": "estimado", "fonte": "planilha"},
        "dono.lim.autonomia": {"valor": "só sugere", "status": "confirmada"},
    },
}


def test_carga_preserva_status_e_e_idempotente(cenario, tmp_path):
    arq = tmp_path / "q.json"
    arq.write_text(json.dumps(DADOS), encoding="utf-8")
    with sys_session() as s:
        r = carga.carregar_arquivo(s, arq, hotel_id=cenario["hotel_id"])
    assert r["especialista"] == {"respostas": 3, "versoes_novas": 3, "por_status": {"validar": 2, "confirmada": 1}}
    assert r["dono"]["por_status"] == {"estimado": 1, "confirmada": 1}

    with sys_session() as s:
        vig = service.vigentes(s, city_id=cenario["city_id"], hotel_id=cenario["hotel_id"])
        assert vig["esp.semana.indice_dia"]["status"] == "validar"
        assert "coleta automática" in vig["esp.semana.legislativa_fonte"]["observacao"]
        assert vig["esp.comp.seguir"]["status"] == "confirmada"  # sem marcação = confirmada
        assert vig["dono.lim.variacao"]["valor"] == 15
        assert vig["dono.lim.variacao"]["fonte"] == "planilha"
        assert s.scalar(select(AuditLog).where(AuditLog.acao == "carregar_questionario").limit(1)) is not None

    # rodar de novo não cria versão; mudar o status (validado) cria a versão 2
    with sys_session() as s:
        assert carga.carregar(s, DADOS, hotel_id=cenario["hotel_id"])["especialista"]["versoes_novas"] == 0
    validado = json.loads(json.dumps(DADOS))
    validado["especialista"]["esp.semana.indice_dia"]["status"] = "confirmada"
    with sys_session() as s:
        assert carga.carregar(s, validado)["especialista"]["versoes_novas"] == 1
        vig = service.vigentes(s, city_id=cenario["city_id"])
        assert vig["esp.semana.indice_dia"]["versao"] == 2 and vig["esp.semana.indice_dia"]["status"] == "confirmada"
        assert len(s.scalars(select(KnowledgeAnswer).where(KnowledgeAnswer.pergunta_id == "esp.semana.indice_dia")).all()) == 2


def test_carga_sem_hotel_pula_parte_do_dono(cenario):
    with sys_session() as s:
        r = carga.carregar(s, DADOS)
    assert "pulada" in r["dono"]


def test_carga_rejeita_status_invalido(cenario):
    ruim = json.loads(json.dumps(DADOS))
    ruim["especialista"]["esp.comp.seguir"]["status"] = "talvez"
    with sys_session() as s, pytest.raises(service.RespostaInvalida):
        carga.carregar(s, ruim)


def test_api_aceita_status(cenario, client):
    sup = criar_usuario(Role.supervisor, None)
    h = {"Authorization": f"Bearer {sup}"}
    body = {"city_id": str(cenario["city_id"]), "respostas": {"esp.comp.reacao": "repasse de 50%"},
            "meta": {"esp.comp.reacao": {"status": "validar", "observacao": "rascunho"}}}
    assert client.put("/knowledge/answers", json=body, headers=h).status_code == 200
    vig = client.get("/knowledge/answers", params={"city_id": str(cenario["city_id"])}, headers=h).json()
    assert vig["esp.comp.reacao"]["status"] == "validar"
    body["meta"] = {"esp.comp.reacao": {"status": "talvez"}}
    assert client.put("/knowledge/answers", json=body, headers=h).status_code == 422
