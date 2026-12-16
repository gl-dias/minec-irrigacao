"""
Login opcional do painel.

Sem senha, o servidor funciona como sempre (aula, demonstração, simulação).
Com senha, quem está na mesma rede precisa entrar antes de usar o painel:

    python servidor/servidor.py --senha "minha senha"
    MINEC_SENHA="minha senha" python servidor/servidor.py

A senha nunca é gravada: o servidor guarda só o hash (PBKDF2-SHA256 com sal
aleatório) enquanto está rodando. Depois do login, o navegador recebe um
cookie de sessão HttpOnly e SameSite=Strict, válido por 12 horas.

O endpoint do ESP32 (/api/esp32/sync) continua aberto, porque o firmware
não guarda sessão: ele só envia leituras e recebe o estado dos relés.
"""

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Callable, Dict, List, Optional

NOME_COOKIE = "minec_sessao"
DURACAO_SESSAO = 12 * 3600      # s
TENTATIVAS_POR_JANELA = 5       # senhas erradas por IP antes do bloqueio
JANELA_TENTATIVAS = 60.0        # s
ITERACOES_PBKDF2 = 200_000


def _hash(senha: str, sal: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal, ITERACOES_PBKDF2)


class Autenticacao:
    def __init__(self, senha: Optional[str] = None, relogio: Callable[[], float] = time.time):
        self.ativa = bool(senha)
        self.relogio = relogio
        self._sal = os.urandom(16)
        self._hash = _hash(senha, self._sal) if senha else None
        self._sessoes: Dict[str, float] = {}       # token -> instante em que expira
        self._falhas: Dict[str, List[float]] = {}  # ip -> instantes das senhas erradas
        self._lock = threading.Lock()

    def bloqueado(self, ip: str) -> bool:
        """Depois de TENTATIVAS_POR_JANELA senhas erradas, o IP espera a janela passar."""
        agora = self.relogio()
        with self._lock:
            recentes = [t for t in self._falhas.get(ip, []) if agora - t < JANELA_TENTATIVAS]
            self._falhas[ip] = recentes
            return len(recentes) >= TENTATIVAS_POR_JANELA

    def entrar(self, senha, ip: str) -> Optional[str]:
        """Devolve o token da sessão nova, ou None se a senha estiver errada."""
        if not self.ativa:
            return None
        certo = isinstance(senha, str) and hmac.compare_digest(_hash(senha, self._sal), self._hash)
        agora = self.relogio()
        with self._lock:
            if not certo:
                self._falhas.setdefault(ip, []).append(agora)
                return None
            self._falhas.pop(ip, None)
            # aproveita para limpar sessões vencidas
            self._sessoes = {t: fim for t, fim in self._sessoes.items() if fim > agora}
            token = secrets.token_urlsafe(32)
            self._sessoes[token] = agora + DURACAO_SESSAO
            return token

    def valida(self, token: Optional[str]) -> bool:
        if not self.ativa:
            return True
        if not token:
            return False
        with self._lock:
            fim = self._sessoes.get(token)
            if fim is None:
                return False
            if fim <= self.relogio():
                self._sessoes.pop(token, None)
                return False
            return True

    def sair(self, token: Optional[str]):
        with self._lock:
            self._sessoes.pop(token or "", None)

    @staticmethod
    def cookie(token: str) -> str:
        return f"{NOME_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={DURACAO_SESSAO}"

    @staticmethod
    def cookie_apagado() -> str:
        return f"{NOME_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
