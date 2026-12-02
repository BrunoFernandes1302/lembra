"""Conta-robô que mantém o Supabase gratuito acordado (lembra/manter_vivo.py)."""

from typing import ClassVar

from lembra import manter_vivo
from lembra.supabase import MSG_BANCO_FORA, ErroSupabase

AMBIENTE = {
    "SUPABASE_URL": "https://exemplo.supabase.co",
    "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_x",
    "ROBO_EMAIL": "robo@exemplo.com",
    "ROBO_SENHA": "senha-secreta",
}


class _AuthFalso:
    def __init__(self, url, chave):
        pass

    def entrar(self, email, senha):
        assert (email, senha) == ("robo@exemplo.com", "senha-secreta")
        return {"access_token": "cracha"}


class _RepoFalso:
    lido: ClassVar[list[str]] = []

    def __init__(self, url, chave, token):
        assert token == "cracha", "lê com o crachá do robô (passa pelo RLS), não anônimo"

    def listar_memorias(self, limite=200):
        self.lido.append("memorias")
        return [{"id": 1}]

    def listar_categorias(self):
        self.lido.append("categorias")
        return []

    def obter_config(self):
        self.lido.append("config")


def test_visita_entra_e_le_como_um_usuario(monkeypatch, capsys):
    monkeypatch.setattr(manter_vivo, "SupabaseAuth", _AuthFalso)
    monkeypatch.setattr(manter_vivo, "RepositorioSupabase", _RepoFalso)
    _RepoFalso.lido = []
    assert manter_vivo.main(AMBIENTE) == 0
    assert _RepoFalso.lido == ["memorias", "categorias", "config"]
    assert "Visita ok" in capsys.readouterr().out


def test_banco_fora_sai_com_erro_sem_vazar_credenciais(monkeypatch, capsys):
    class _AuthForaDoAr(_AuthFalso):
        def entrar(self, email, senha):
            raise ErroSupabase(503, MSG_BANCO_FORA)

    monkeypatch.setattr(manter_vivo, "SupabaseAuth", _AuthForaDoAr)
    assert manter_vivo.main(AMBIENTE) == 1, "código 1 = job vermelho = e-mail de alerta do GitHub"
    saida = capsys.readouterr()
    assert "503" in saida.err
    assert "senha-secreta" not in saida.out + saida.err
    assert "robo@exemplo.com" not in saida.out + saida.err


def test_sem_configuracao_avisa_o_que_falta(capsys):
    assert manter_vivo.main({**AMBIENTE, "ROBO_SENHA": ""}) == 1
    assert "ROBO_SENHA" in capsys.readouterr().err
