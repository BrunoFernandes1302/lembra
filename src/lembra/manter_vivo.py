"""Mantém o projeto gratuito do Supabase acordado, agindo como um usuário de verdade.

Por que existe: o Supabase pausa o projeto gratuito com pouca *atividade de usuário* na semana.
O ping antigo (/saude/banco, 1 consulta por dia SEM login) não bastou: o banco foi pausado mesmo
assim (docs/conceitos.md, seção 12.3). Aqui uma conta-robô faz o que uma pessoa faz ao abrir o app:
ENTRA (login: grava sessão no Auth) e LÊ os próprios dados (memórias, categorias, configuração),
sempre com o crachá dela, passando pelo RLS como qualquer usuário.

Quem chama: o GitHub Actions (.github/workflows/manter-banco-vivo.yml), a cada 4 horas.
Se falhar, sai com código 1: o job fica vermelho e o GitHub manda e-mail ao dono (= alarme grátis).

Uso: SUPABASE_URL=... SUPABASE_PUBLISHABLE_KEY=... ROBO_EMAIL=... ROBO_SENHA=... \
     python -m lembra.manter_vivo
"""

from __future__ import annotations

import os
import sys

from lembra.supabase import ErroSupabase, RepositorioSupabase, SupabaseAuth

VARIAVEIS = ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "ROBO_EMAIL", "ROBO_SENHA")


def visita(url: str, chave_publica: str, email: str, senha: str) -> dict:
    """Uma "visita" completa da conta-robô. Devolve um resumo do que leu (para o log)."""
    sessao = SupabaseAuth(url, chave_publica).entrar(email, senha)
    repo = RepositorioSupabase(url, chave_publica, sessao["access_token"])
    return {
        "memorias": len(repo.listar_memorias(limite=20)),
        "categorias": len(repo.listar_categorias()),
        "config": repo.obter_config() is not None,
    }


def main(ambiente: dict[str, str] | None = None) -> int:
    amb = os.environ if ambiente is None else ambiente
    faltando = [v for v in VARIAVEIS if not amb.get(v)]
    if faltando:
        print(f"Faltam variáveis: {', '.join(faltando)}", file=sys.stderr)
        return 1
    try:
        resumo = visita(amb["SUPABASE_URL"], amb["SUPABASE_PUBLISHABLE_KEY"], amb["ROBO_EMAIL"], amb["ROBO_SENHA"])
    except ErroSupabase as e:
        # Nunca imprime e-mail nem senha: o log do Actions de um repositório público é público.
        print(f"Banco não respondeu como esperado (HTTP {e.status}): {e.mensagem}", file=sys.stderr)
        return 1
    print(f"Visita ok: {resumo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
