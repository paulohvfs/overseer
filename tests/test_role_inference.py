"""The role that Overseer takes from the words of a request.

The role decides what the agent may do: without `write_access`, claude runs with `--permission-mode plan` and codex
with `-s read-only`. The role `visual` leaves codex out.
"""

from __future__ import annotations

import io
import pathlib
import tempfile
import threading
import unittest
from typing import List, Optional, Sequence, Tuple

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter, ProviderResult
from overseer.specialists import get_specialist, infer_role_from_instruction, role_after_steer

from tests.helpers import NOW, init_repo, write_claude_quota, write_codex_quota


class RecordingAdapter(ProviderAdapter):
    """Starts no process: it notes the provider and the role, and answers."""

    def __init__(self, name: str, repo_root: pathlib.Path, calls: List[Tuple[str, str]]) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._calls = calls

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        self._calls.append((self.name, role))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("nothing changed\n", encoding="utf-8")
        return ProviderResult(self.name, role, "DONE", 0, out_path, pathlib.Path(f"{out_path}.log"))


class Harness:
    """A repository where only codex has quota: claude is at its limit and agy has no data."""

    def __init__(self, root: pathlib.Path) -> None:
        self.repo = init_repo(root)

        home = root / "home"
        write_claude_quota(home, 95.0, 30.0)
        write_codex_quota(home, 10.0, 20.0)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name in ("claude", "codex", "agy"):
            exe = fake_bin / name
            exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            exe.chmod(0o755)

        self.calls: List[Tuple[str, str]] = []
        adapters = {n: RecordingAdapter(n, self.repo, self.calls) for n in ("claude", "codex", "antigravity")}
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo),
            out_stream=io.StringIO(),
            home_dir=home,
            base_env={"PATH": str(fake_bin)},
            adapters=adapters,
            agy_usage_runner=lambda _env: (1, ""),
            now_fn=lambda: NOW,
        )


def _role_for(text: str, *, autonomous: bool) -> Tuple[str, str, str]:
    """Returns the role that the adapter got, the status of the turn and the reason of the pause."""
    with tempfile.TemporaryDirectory() as td:
        h = Harness(pathlib.Path(td))
        outcome = h.ov.ask(text, autonomous_step=1 if autonomous else None)
        role = h.calls[0][1] if h.calls else ""
        return role, outcome.status, outcome.pause_reason


AUTONOMOUS_GOALS: Sequence[str] = (
    "Fix the search endpoint pagination bug",
    "Implement the search endpoint from task 3",
    "Add the audit log table and write the migration",
    "Implement the review form on the product page",
    "Refactor the code review webhook handler",
)

CHAT_WRITE_REQUESTS: Sequence[str] = (
    "Add a search box to the navbar",
    "Implement the review form on the product page",
    "Fix the typo in the audit log message",
    "Create the explain-plan helper script in tools/",
)


# Ordinary requests, in the words of a user, by the access that each one needs.
NEED_TO_WRITE: Sequence[str] = (
    "Translate the error messages to Spanish, don't edit the code around them",
    "Format the file with black, don't change the logic",
    "Clean up the imports in utils.py, don't touch anything else",
    "Commit what is staged, don't edit any files",
    "Document the public functions in api.py, don't change the code",
    "Undo the last change to config.yml, no other changes",
    "Don't touch the code, update the CHANGELOG",
    "Don't change the code, only the comments",
    "Squash the last two commits without changing the code",
    "Add tests only, no changes to the code",
    "Don't change anything else, only bump the copyright year",
    "Open a PR with the current branch, don't touch the code",
    "Convert the tests to pytest and don't change the code",
    "Extract the validation into a helper without changing the behaviour",
    "Review the diff and leave your comments in REVIEW.md, do not change the code",
    "Write a script that lists unused files, don't change the code",
    "Take a screenshot of the checkout page, don't change the code",
    "Set the timeout to 30s in the env file, don't change the code",
    "Publish the package, no code changes",
    "Review the module and simplify the error handling",
    "Explain the failing test, then make it pass",
    "The save button does not change anything, fix it",
    "The dialog closes without changing anything",
    "Audit the dependencies and bump the old ones",
    "Traduz os comentários para inglês, sem mexer no código",
    "Formata o arquivo, não muda a lógica",
    "Roda a migração e não mexe no código",
    "Sobe a versão para 2.1, sem alterar o código",
    "Não mexe em nada, só ajusta o padding do botão",
    "Revisa o PR e corrige o que achar",
    "Explica o que esse script faz e documenta no README",
    "Não altere o código, só atualize o CHANGELOG",
    "Faz o commit do que está pronto, sem mudar o código",
    "Escreve um teste para o parser, não altera o código",
    "Arruma a indentação, não muda mais nada",
    "Reverte o último commit, não mexe em mais nada",
    "Cria uma branch nova, sem alterar os arquivos",
    "O botão de salvar não muda nada na tela, corrige",
    "Abre um PR com a branch atual, não mexe no código",
    "Revise os textos da tela e melhore a gramática",
    "Resize the logo to 40px. Do not touch the code of the other pages.",
    "Please move the helpers to lib/, without touching the code inside them",
    "Deduplicate the fixtures, don't change the code",
    "Do not change any files except README.md: add a section about Docker",
    "Lock the dependency versions but don't change the code",
    "Don't change anything, just run prettier and commit the result",
    "Don't change anything, just bump the version",
    "Don't change anything but the title",
    "Nothing fancy: rewrite the intro, don't touch the code samples",
    "Export the schema to docs/schema.sql, no code changes",
    "Switch the license to MIT. No code changes.",
    "Cherry-pick abc123 onto main, do not modify the code",
    "Hey, can you regenerate the snapshots? Don't touch the code",
    "Could you please tidy up the changelog without changing the code?",
    "Check the spelling in the docs and fix it, don't touch the code",
    "Look at the failing test and fix it",
    "Go through the TODOs and close the easy ones",
    "Review the copy on the landing page and shorten it",
    "Review the migration, then run it and commit",
    "Explain the bug in a comment above the function",
    "Read the spec and implement it. Don't change the tests.",
    "When I click save nothing changes",
    "Saving the form doesn't change anything in the database",
    "Ajeita o alinhamento da tabela, sem mexer no código",
    "Passa o README para inglês, não mexe no código",
    "Sem mexer no código, atualiza as dependências",
    "Não altere nada além do título",
    "Não muda nada, só renomeia o arquivo para config.json",
    "Não mexa em nada, só remova o console.log",
    "Pode traduzir os comentários? Não altere o código",
    "Revisa a documentação e completa o que faltar",
    "Revise o texto e encurte os parágrafos",
    "Olha esse erro e resolve",
    "Vê por que o teste falha e corrige",
    "Quero que você revise o módulo e corrija os erros",
    "Analise o layout e arrume os espaçamentos, sem alterar o código do backend",
    "Commita e pusha, sem mexer no código",
    "Translate the README to Portuguese, don't touch the code",
    "Bump the version to 1.3.0, no code changes",
    "Generate the API docs. Do not change the code.",
    "Install the missing dependency, no code changes",
    "Run the migration, don't change the code",
    "Reproduce the bug with a failing test, don't fix it",
    "Traduza o README para inglês, não altere o código",
    "Gere a documentação da API, não altere o código",
    "Revisa o código e conserta os bugs",
    "Revisa o módulo de auth e arruma o que encontrar",
    "Me explica o erro e conserta",
    "Revise o layout da tela e ajuste os espaçamentos",
    "Don't change anything, just fix the typo in the title",
    "Do not change anything, only update the version in package.json",
    "Don't touch anything, just rename the button to Save",
    "Do not modify anything, just add a log line in save()",
    "Fix the header. Don't change anything.",
    "Não altere nada, só corrija o typo no título",
    "Não mude nada, apenas adicione o teste",
    "Review the code and fix the bugs",
    "Revisa e conserta",
    "Alphabetize the keys in en.json and don't touch the code",
    "Create a new branch called release-2 but don't change anything in it",
    "Put a warning at the top of the README. Don't change anything else",
    "Don't change the code, just reword the comment in line 10",
    "Don't change anything, just reword the comment in line 10",
    "We need a Portuguese version of the docs. Do not touch the code.",
    "Swap the logo, no code changes needed",
    "Hide the banner without changing the code of the header",
    "Review the error messages and make them friendlier",
    "Review my essay in notes.md and tighten the wording",
    "The tests don't change anything in the db, why? fix that",
    "Pin numpy to 1.26 and don't modify any other files",
    "Find the dead code and delete it",
    "Tell me what is wrong with the build and then fix it",
    "Look for typos in the docs and correct them. Don't touch the code.",
    "Coloca o projeto em inglês, sem mexer no código",
    "Reescreve o README, não toca no código",
    "Não altera nada além do README: corrige os links",
    "Não mexe no código, só organiza as pastas",
    "Não mexe em nada, só organiza os imports",
    "Revisa o texto do README e deixa mais curto",
    "Procura os TODOs antigos e apaga",
    "Faz o deploy em staging sem alterar o código",
)

ONLY_WANT_AN_ANSWER: Sequence[str] = (
    "Why is the build slow? No changes please",
    "What does this regex do? Don't touch the file",
    "How would you split this class? Don't write any code yet",
    "Plan the migration to Postgres, no code yet",
    "Compare the two parsers and tell me which is faster. Don't edit anything.",
    "Estimate how long it takes to add OAuth; don't start coding",
    "Check if the login route is rate limited, don't fix it",
    "Summarize the last 5 commits, don't change the repo",
    "Is there a race in this function? Don't change it.",
    "Could you look into the flaky test without changing the code",
    "Show me the callers of parse_args without editing the file",
    "The deploy script is failing, don't change anything, just tell me why",
    "I only want an explanation, no edits",
    "Tell me how you would fix the memory leak. Do not touch the code.",
    "Give me three options for the caching layer, don't implement any of them",
    "List the TODOs in the repo and don't fix them",
    "Find where the token is refreshed, do not modify the code",
    "Investigate why CI is red, no code changes",
    "Do a security review of the upload endpoint, don't change the code",
    "Explain how to add a field and update the index. Don't change anything.",
    "Should we add, change or drop the index? Don't change anything.",
    "Run the linter without changing anything",
    "Review the README and commit messages",
    "Is this safe to delete? Don't delete it",
    "Por que o teste de login quebra? Não mexe em nada",
    "Como funciona o cache? Não altere o código",
    "Me diz onde o token é renovado, sem alterar nada",
    "Lista os endpoints sem teste, não mude nada",
    "Compara os dois parsers e me fala qual é mais rápido, não mexa no código",
    "Não mexe em nada, só me explica o erro",
    "Analisa o módulo de pagamento e não corrija nada",
    "Revisa o PR, não corrige nada",
    "Planeja a refatoração do router, não escreve código ainda",
    "Quero um plano, sem código por enquanto",
    "Verifica se a rota exige login, não conserta",
    "Resume os últimos commits, não altera nada",
    "Dá uma olhada no erro do build, não muda nada",
    "O que essa função faz? Não precisa mudar nada",
    "Acha a causa do vazamento de memória, mas não corrige ainda",
    "Faz uma revisão de segurança do upload, sem mexer no código",
    "Me mostra quem chama parse_args, não edita nada",
    "Qual é a melhor forma de separar essa classe? Não implementa ainda",
    "Explica o erro e não conserta",
    "Me ajuda a entender esse módulo, sem alterar nada",
    "O login usa cache? Não altere o código",
    "Explica como adicionar um campo e atualizar o índice, não altere nada",
    "Quick question: what does main() return? don't change anything",
    "Can we drop Python 3.9? Don't change the code yet",
    "Tell me if the retry logic is right. No edits.",
    "Please have a look at router.py, don't edit it",
    "I'm just curious how the lock works, don't change anything",
    "Walk me through the build. Don't touch any files.",
    "Don't write code, just answer: is Redis needed here?",
    "Before we start: do not edit anything. What would you change, and how would you test it?",
    "Propose a fix for the race, but don't implement it yet",
    "Draft a plan for the migration, do not touch the code",
    "What would break if I remove this flag, rename the option and update the docs? Don't change the code.",
    "Don't change anything. Explain this:\nerror: lockfile is out of date\nupdate the lockfile and try again",
    "Review a.py and b.py",
    "Review the last commit and tell me if it is safe to merge",
    "Review the PR and list the risks",
    "Review the auth module and its tests",
    "Audit the permissions and report what you find",
    "Explain how the server starts and loads the config",
    "Explain the difference between merge and rebase",
    "Dá para usar Redis aqui? Não altere nada",
    "Sem alterar o código, me fala como melhorar a performance",
    "Me explica como funciona o gate e por que ele pausa. Não mexe em nada.",
    "Só quero entender o fluxo, não altera nada",
    "Faz uma análise do banco, não muda nada",
    "Sugere nomes melhores para as variáveis, não altere o código",
    "Não precisa corrigir, só me diz onde está o erro",
    "Quais arquivos eu teria que mudar para adicionar um provider? Não mexe no código",
    "Tem como simplificar isso? Não altera ainda",
    "Revisa o último commit e me diz se posso fazer o merge",
    "Revisa os testes e aponta o que falta",
    "Explica o que muda entre a v1 e a v2",
    "Faz um plano para migrar o banco, sem mexer no código",
    "Não faça nada ainda, só me explica o plano",
    "Tell me how to fix it, don't change anything",
    "Without making any changes, tell me what the deploy script does",
    "I'd like to know if we can drop Redis. Don't change anything",
    "Is it possible to speed this up? Please don't make changes yet.",
    "Read the logs and tell me what happened, don't fix anything",
    "Any idea why this fails? don't touch the code",
    "Which tests cover login? Do not edit them",
    "Think about how we could split this module. Don't write code yet.",
    "Give me your opinion on this design, don't change the files",
    "Just answer, don't edit: does foo() block?",
    "Review the changes on this branch. Do not fix anything, only comment.",
    "Review the parser, the lexer and the printer",
    "Explain how to install, configure and run it",
    "Não toca em nada, só me fala o que está errado",
    "Quero só a sua opinião, não altera nada",
    "Me conta como esse script funciona. Não mexe em nada",
    "Sem escrever código, como você resolveria isso?",
    "Por enquanto não muda nada, só levanta os problemas",
    "Está certo esse cálculo? Não precisa corrigir",
    "Onde a gente valida o CPF? Não altera",
)

# The words alone do not tell these. A row that starts to work has to leave this list.
KNOWN_WRONG = {
    "Explain the bug in a comment above the function",
    "Is this safe to delete? Don't delete it",
    "Revisa o texto do README e deixa mais curto",
}

NOTHING_IS_TO_CHANGE = (
    "Don't change anything", "Do not edit any files", "No edits", "Do not modify anything yet",
    "I don't want you to change anything", "Não altere nada", "Não mexe em nada", "Sem alterar nada",
)


class TestRoleInference(unittest.TestCase):
    def test_autonomous_goal_is_never_run_read_only(self) -> None:
        """`overseer continue "<goal>"` with a goal that has "search", "audit" or "review" in it."""
        for goal in AUTONOMOUS_GOALS:
            with self.subTest(goal=goal):
                role, status, reason = _role_for(goal, autonomous=True)
                self.assertTrue(role, f"status={status} reason={reason!r}")
                self.assertTrue(
                    get_specialist(role).write_access,
                    role,
                )

    def test_autonomous_goal_mentioning_layout_still_runs_on_codex(self) -> None:
        """The word "layout" alone would give the role `visual`, which leaves codex out, and codex is the only
        one available."""
        for goal in ("Fix the layout bug in the navbar", "Implement the layout engine"):
            with self.subTest(goal=goal):
                role, status, reason = _role_for(goal, autonomous=True)
                self.assertTrue(role, f"status={status} reason={reason!r}")

    def test_chat_request_that_starts_with_a_write_verb_can_write(self) -> None:
        """Add, Implement, Fix, Create, with "search", "review", "audit" or "explain" further on."""
        for text in CHAT_WRITE_REQUESTS:
            with self.subTest(prompt=text):
                role, status, reason = _role_for(text, autonomous=False)
                self.assertTrue(role, f"status={status} reason={reason!r}")
                self.assertTrue(
                    get_specialist(role).write_access,
                    role,
                )

    def test_chat_write_request_about_layout_runs_on_codex(self) -> None:
        for text in ("Fix the layout bug in the navbar", "Corrija o layout da navbar"):
            with self.subTest(prompt=text):
                role, status, reason = _role_for(text, autonomous=False)
                self.assertTrue(role, f"request not executed: status={status} reason={reason!r}")

    def test_explicit_role_wins_in_the_autonomous_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td))
            h.ov.ask("Build the feature", role="review", autonomous_step=1)
            h.ov.session.save({**h.ov.session.load(), "pinned_role": "explore"})
            h.ov.ask("Build the feature", autonomous_step=1)
            self.assertEqual([role for _name, role in h.calls], ["review", "explore"])


class TestGuessedVisualRole(unittest.TestCase):
    def test_without_a_provider_that_sees_only_the_users_choice_refuses(self) -> None:
        text = "The screenshot button does nothing"
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td))
            for name in ("claude", "agy"):
                (pathlib.Path(td) / "bin" / name).unlink()
            self.assertTrue(h.ov.ask(text).ok)
            h.ov.session.set_pinned_role("visual")
            self.assertIn("vision-capable", h.ov.ask(text).pause_reason)
            self.assertEqual(h.calls, [("codex", "chat")])


class TestInferredRole(unittest.TestCase):
    def test_autonomous_goal_is_always_implementation(self) -> None:
        for goal in ("Review the open tasks and continue", "Take a screenshot of each page", "Find the root cause"):
            with self.subTest(goal=goal):
                self.assertEqual(infer_role_from_instruction(goal, autonomous=True), "implement")

    def test_word_about_the_code_does_not_make_the_chat_read_only(self) -> None:
        for text in (
            "The search box is broken",
            "Search results come in the wrong order",
            "Users cannot open the review form",
            "Can you add a search box to the navbar?",
            "Por favor, adicione a tela de review",
            "Revise the README introduction",
        ):
            with self.subTest(prompt=text):
                self.assertTrue(get_specialist(infer_role_from_instruction(text)).write_access)

    def test_reading_followed_by_writing_can_write(self) -> None:
        for text in (
            "Review the auth module and fix what you find",
            "Search for usages of foo, then replace them with bar",
            "Audit the dependencies:\n- update the outdated ones",
        ):
            with self.subTest(prompt=text):
                self.assertTrue(get_specialist(infer_role_from_instruction(text)).write_access)

    def test_request_that_says_not_to_edit_is_read_only(self) -> None:
        for text, role in (
            ("Do not change anything: review a.py", "review"),
            ("Don't edit any files. Review the auth module", "review"),
            ("Don\u2019t touch the code, just review a.py", "review"),
            ("Please do not change anything just audit the auth module", "review"),
            ("Review a.py. Change nothing.", "review"),
            ("Review a.py, do not change anything, then write what you found", "review"),
            ("No edits: re-review the last commit", "re_review"),
            ("Without changing anything, explain how login works", "explore"),
            ("Without changing the code, explain how login works", "explore"),
            ("Do not change anything. Why does the login test fail?", "explore"),
            ("Why does the login test fail? Don't change anything yet", "explore"),
            ("Tell me why task 3 failed without changing anything", "explore"),
            ("Don't implement anything yet, give me a plan", "explore"),
            ("Do not edit anything, write a summary of the architecture", "explore"),
            ("Find the root cause of the crash and do not fix anything", "explore"),
            ("Do not change the code. Take a look at the visual glitch in the screenshot", "explore"),
            ("The build is red. No changes, please.", "explore"),
            ("I don't want you to change anything, review a.py", "review"),
            ("You must not make any code changes: audit the auth module", "review"),
            ("Look at a.py and tell me what is wrong. Don't edit it.", "explore"),
            ("Do not run the tests, just review a.py", "review"),
            ("Não altere nada: revise o módulo a", "review"),
            ("Sem alterar nada, explique como o login funciona", "explore"),
            ("Não mexe em nada, só revisa o módulo a", "review"),
            ("Não faça alterações, me diz por que o teste falha", "explore"),
        ):
            with self.subTest(prompt=text):
                self.assertEqual(infer_role_from_instruction(text), role)
                self.assertFalse(get_specialist(role).write_access)

    def test_each_request_gets_the_access_it_needs(self) -> None:
        wrong = {
            text
            for texts, writes in ((NEED_TO_WRITE, True), (ONLY_WANT_AN_ANSWER, False))
            for text in texts
            if get_specialist(infer_role_from_instruction(text)).write_access != writes
        }
        self.assertEqual(wrong, KNOWN_WRONG)

    def test_ban_on_every_edit_yields_only_to_an_order_next_to_it(self) -> None:
        for writes, requests in (
            (True, ("just fix the typo", "translate the title to Spanish", "só corrige o typo", "apenas adiciona o teste")),
            (False, (
                "tell me how to fix the login bug",
                "describe the steps to build, install and configure it",
                "give me a plan to refactor the router and update the docs",
                "what should we rename, move or delete?",
                "write a summary of what you would change",
                "me diz o que você mudaria e como corrigir",
                "verifica se a build gera o arquivo e atualiza o cache",
            )),
        ):
            for ban in NOTHING_IS_TO_CHANGE:
                for request in requests:
                    sentence = request if request.endswith("?") else f"{request}."
                    for text in (f"{ban}, {request}", f"{ban}. {request.capitalize()}", f"{sentence.capitalize()} {ban}."):
                        with self.subTest(prompt=text):
                            self.assertEqual(get_specialist(infer_role_from_instruction(text)).write_access, writes)

    def test_steer_changes_the_role_only_when_it_asks_for_another_access(self) -> None:
        for role, steer, expected in (
            ("explore", "ok, now fix it", "chat"),
            ("review", "agora corrige", "chat"),
            ("explore", "go ahead", "chat"),
            ("explore", "you can edit now", "chat"),
            ("chat", "stop: don't change anything, just tell me what you found", "explore"),
            ("investigate", "Don't touch the code", "explore"),
            ("chat", "no edits, review it", "review"),
            ("explore", "use the other file", "explore"),
            ("explore", "faster", "explore"),
            ("explore", "make it short", "explore"),
            ("review", "then write what you found", "review"),
            ("review", "don't change anything", "review"),
            ("explore", "don't fix it, just tell me how", "explore"),
            ("chat", "use the other file", "chat"),
            ("chat", "explain it first", "chat"),
            ("chat", "don't change anything else", "chat"),
            ("investigate", "now fix it", "investigate"),
        ):
            with self.subTest(role=role, steer=steer):
                self.assertEqual(role_after_steer(role, steer), expected)

    def test_limit_on_the_work_does_not_forbid_the_work(self) -> None:
        for text in (
            "Do not change the API; fix the bug",
            "Without changing the API, fix the bug",
            "Don't change the tests, the login is broken",
            "Fix the login bug and don't change anything else",
            "Fix the login bug. Don't touch any files outside src",
            "Add a test for the parser, do not change the code",
            "Do not edit .env, the port is wrong in the config",
            "Fix this file:\n// Code generated by mockgen. DO NOT EDIT.\npackage x",
            "This file does not compile:\n// Code generated by mockgen. DO NOT EDIT.\npackage x",
            "Do not change the API; review a.py and fix what you find",
            "The settings page says there are no changes, get it working",
            "Corrija o login sem mudar a API",
        ):
            with self.subTest(prompt=text):
                self.assertTrue(get_specialist(infer_role_from_instruction(text)).write_access)

    def test_noun_that_opens_a_problem_to_solve_is_no_request_to_read(self) -> None:
        for text in (
            "Audit log page returns 500, please solve it",
            "Review apps fail on CI, get them green",
            "Review form is broken and please fix it",
        ):
            with self.subTest(prompt=text):
                self.assertTrue(get_specialist(infer_role_from_instruction(text)).write_access)

    def test_screen_words_do_not_ask_for_a_capture(self) -> None:
        for text in ("the layout breaks on mobile", "Visual Studio Code tasks file is wrong"):
            with self.subTest(prompt=text):
                self.assertEqual(infer_role_from_instruction(text), "chat")
                self.assertEqual(_role_for(text, autonomous=False)[0], "chat")

    def test_clear_reading_request_keeps_its_role(self) -> None:
        for text, role in (
            ("Review the latest commit", "review"),
            ("Please audit the auth module", "review"),
            ("Do a code review of the last commit", "review"),
            ("Final review of the release", "final_review"),
            ("Do the final review of block 3", "final_review"),
            ("Re-review the last commit", "re_review"),
            ("Can you explain how authentication works in this repo?", "explore"),
            ("Search for the router definition", "explore"),
            ("Onde fica o roteador?", "explore"),
            ("Explique o roteador", "explore"),
            ("Just review the auth module", "review"),
            ("I want you to review the auth module", "review"),
            ("I'd like you to explain the router", "explore"),
            ("faça um review do módulo a", "review"),
            ("faz um review do modulo a", "review"),
            ("Pode me fazer uma revisão do PR 3?", "review"),
            ("revise o módulo a", "review"),
            ("Revise a última alteração", "review"),
            ("Quero que você revise os testes", "review"),
            ("revisa a branch", "review"),
            ("Take a screenshot of the home page", "visual"),
            ("Find the root cause of the crash", "investigate"),
        ):
            with self.subTest(prompt=text):
                self.assertEqual(infer_role_from_instruction(text), role)


class TestNoticeOfATurnThatCannotWrite(unittest.TestCase):
    """The role was a guess, and the agent would only say that it cannot edit."""

    def told(self, text: str, *, role: str = "", pinned: str = "") -> str:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td))
            h.ov.session.set_pinned_role(pinned)
            self.assertEqual(h.ov.ask(text, role=role).status, "DONE")
            assert isinstance(h.ov.out, io.StringIO)
            return h.ov.out.getvalue()

    def test_a_guessed_role_is_told_once(self) -> None:
        told = self.told("Explain the router")
        self.assertEqual(told.count("this turn cannot edit files: its role, explore, was guessed from your text."), 1)

    def test_a_role_that_writes_or_that_the_user_chose_is_not(self) -> None:
        for text, options in (("Fix the typo", {}), ("Explain the router", {"role": "explore"}), ("Explain the router", {"pinned": "explore"})):
            with self.subTest(text=text, **options):
                self.assertNotIn("cannot edit", self.told(text, **options))


if __name__ == "__main__":
    unittest.main()
