"""
Conexões com o banco reaproveitadas (pool).

Antes, cada página abria uma conexão nova com o Neon (TLS + login a cada clique),
o que custa bem mais que a consulta em si. Agora as conexões ficam abertas e são
reaproveitadas. Use sempre:

    conn = conectar()
    ...
    conn.close()   # devolve a conexão para o pool (não fecha de verdade)

Se alguma rota esquecer o close() (por exemplo, por causa de um erro), a conexão é
devolvida sozinha no fim da requisição.
"""
import select
import threading
import time

import psycopg2
import psycopg2.pool
from flask import g, has_app_context

from config import URL_BANCO

MAX_CONEXOES = 10
TESTAR_SE_PARADA_HA = 30  # segundos: conexão parada há mais que isso é testada antes de usar

_pool = None
_trava = threading.Lock()
_ultimo_uso = {}


def _pegar_pool():
    global _pool
    if _pool is None:
        with _trava:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    1, MAX_CONEXOES, URL_BANCO,
                    connect_timeout=30,  # o Neon pode levar alguns segundos para "acordar"
                    keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
                )
    return _pool


class Conexao:
    """Embrulha a conexão do psycopg2: tudo funciona igual, mas close() devolve ao pool."""

    def __init__(self, bruta):
        self._bruta = bruta
        self._devolvida = False

    def __getattr__(self, nome):
        return getattr(self._bruta, nome)

    def close(self):
        if self._devolvida:
            return
        self._devolvida = True
        bruta = self._bruta
        quebrada = bool(bruta.closed)
        if not quebrada:
            try:
                bruta.rollback()  # descarta o que não teve commit, igual ao close() antigo
            except psycopg2.Error:
                quebrada = True
        _ultimo_uso[id(bruta)] = time.time()
        try:
            _pegar_pool().putconn(bruta, close=quebrada)
        except psycopg2.pool.PoolError:
            pass


def _conexao_viva(bruta):
    if bruta.closed:
        return False
    # Conexão parada não deveria ter nada para ler. Se tem, o servidor mandou um aviso de
    # desligamento ou fechou a conexão: descarta sem gastar uma ida ao banco.
    try:
        tem_algo_para_ler, _, _ = select.select([bruta.fileno()], [], [], 0)
        if tem_algo_para_ler:
            return False
    except (OSError, ValueError):
        return False
    if time.time() - _ultimo_uso.get(id(bruta), 0) < TESTAR_SE_PARADA_HA:
        return True
    # Parada há um tempo: o Neon pode ter derrubado. Testa rapidinho.
    try:
        with bruta.cursor() as cur:
            cur.execute('SELECT 1')
        bruta.rollback()
        return True
    except psycopg2.Error:
        return False


def conectar():
    pool = _pegar_pool()
    for _ in range(MAX_CONEXOES + 1):
        bruta = pool.getconn()
        if _conexao_viva(bruta):
            break
        pool.putconn(bruta, close=True)  # joga fora a conexão morta e tenta outra
    else:
        bruta = pool.getconn()

    conn = Conexao(bruta)
    if has_app_context():
        g.setdefault('_conexoes_abertas', []).append(conn)
    return conn


def devolver_conexoes(_erro=None):
    """Chamado pelo Flask no fim de cada requisição."""
    for conn in g.pop('_conexoes_abertas', []):
        conn.close()
