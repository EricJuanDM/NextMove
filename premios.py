"""
PRÊMIOS NEXT MOVE - Votação do grupo em duas etapas.

Etapa 1 (indicacoes): cada pessoa logada escreve um nome por categoria.
Admin: vê quantas vezes cada nome foi citado (agrupando "Julia", "julia ", "Júlia"),
       junta apelidos parecidos ("Juh", "Juli" -> "Julia") e escolhe os finalistas.
Etapa 2 (votacao): cada pessoa vota em 1 finalista por categoria.
Admin: vê os votos e vai revelando o vencedor de cada categoria.
"""
import difflib
import re
import uuid
import unicodedata
from collections import Counter, defaultdict

from psycopg2.extras import execute_values
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from db import conectar as conectar_banco

premios_bp = Blueprint('premios_bp', __name__)

CATEGORIAS_PADRAO = [
    'Melhor bailarino sub 17',
    'Melhor bailarino acima de 18',
    'Alívio cômico',
    'Melhor casal',
    'Maior tagarela',
    'Vacilo do ano',
    'O mais parceiro',
    'Melhor duo',
    'O mais quieto',
    'O mais fofoqueiro',
    'O mais atrasado',
    'Melhor fantasia',
    'Bailarino destaque',
]

ETAPAS = {
    'fechada': 'Fechada (ninguém vê)',
    'indicacoes': 'Etapa 1 - Indicações',
    'votacao': 'Etapa 2 - Votação nos finalistas',
    'encerrada': 'Encerrada (só resultados revelados)',
}

_tabelas_prontas = False


def conectar():
    global _tabelas_prontas
    conn = conectar_banco()
    if not _tabelas_prontas:
        criar_tabelas(conn)
        _tabelas_prontas = True
    return conn


def criar_tabelas(conn):
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_config (
            chave TEXT PRIMARY KEY,
            valor TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_categorias (
            id SERIAL PRIMARY KEY,
            nome TEXT NOT NULL,
            ordem INTEGER DEFAULT 0,
            revelada BOOLEAN DEFAULT FALSE
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_indicacoes (
            id SERIAL PRIMARY KEY,
            categoria_id INTEGER REFERENCES premio_categorias(id) ON DELETE CASCADE,
            usuario_id INTEGER,
            votante TEXT,
            texto TEXT NOT NULL,
            criado_em TIMESTAMP DEFAULT NOW(),
            UNIQUE (categoria_id, usuario_id)
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_apelidos (
            categoria_id INTEGER REFERENCES premio_categorias(id) ON DELETE CASCADE,
            variante TEXT NOT NULL,
            nome_final TEXT NOT NULL,
            PRIMARY KEY (categoria_id, variante)
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_finalistas (
            id SERIAL PRIMARY KEY,
            categoria_id INTEGER REFERENCES premio_categorias(id) ON DELETE CASCADE,
            nome TEXT NOT NULL,
            citacoes INTEGER DEFAULT 0
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS premio_votos (
            id SERIAL PRIMARY KEY,
            categoria_id INTEGER REFERENCES premio_categorias(id) ON DELETE CASCADE,
            finalista_id INTEGER REFERENCES premio_finalistas(id) ON DELETE CASCADE,
            usuario_id INTEGER,
            votante TEXT,
            criado_em TIMESTAMP DEFAULT NOW(),
            UNIQUE (categoria_id, usuario_id)
        )
    ''')
    # Votar sem login: cada pessoa é identificada por um "votante" guardado no navegador dela
    for tabela in ('premio_indicacoes', 'premio_votos'):
        cur.execute(f'ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS votante TEXT')
        cur.execute(f'ALTER TABLE {tabela} ALTER COLUMN usuario_id DROP NOT NULL')
        cur.execute(f"UPDATE {tabela} SET votante = 'u' || usuario_id WHERE votante IS NULL AND usuario_id IS NOT NULL")
        cur.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS {tabela}_votante ON {tabela} (categoria_id, votante)')
    cur.execute("INSERT INTO premio_config (chave, valor) VALUES ('etapa', 'fechada') ON CONFLICT (chave) DO NOTHING")
    cur.execute('SELECT COUNT(*) FROM premio_categorias')
    if cur.fetchone()[0] == 0:
        for i, nome in enumerate(CATEGORIAS_PADRAO):
            cur.execute('INSERT INTO premio_categorias (nome, ordem) VALUES (%s, %s)', (nome, i))
    conn.commit()


# ==========================================
# FUNÇÕES DE APOIO
# ==========================================

def normalizar(texto):
    """'  Júlia!! ' -> 'julia'. Usado para contar nomes escritos de jeitos diferentes como um só."""
    texto = unicodedata.normalize('NFKD', texto or '')
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r'[^a-z0-9& ]+', ' ', texto.lower())
    return re.sub(r'\s+', ' ', texto).strip()


def pegar_votante():
    """Identifica quem está votando, sem login: logado usa a conta, senão um código guardado no navegador."""
    if session.get('usuario_id'):
        return f"u{session['usuario_id']}"
    if not session.get('votante'):
        session['votante'] = 'v' + uuid.uuid4().hex
        session.permanent = True  # o código fica no navegador por 31 dias
    return session['votante']


def eh_admin():
    nivel = session.get('nivel_acesso')
    return bool(nivel) and nivel.lower() in ['admin', 'superadmin']


def pegar_etapa(cur):
    cur.execute("SELECT valor FROM premio_config WHERE chave = 'etapa'")
    linha = cur.fetchone()
    return linha[0] if linha else 'fechada'


def pegar_categorias(cur):
    cur.execute('SELECT id, nome, revelada FROM premio_categorias ORDER BY ordem, id')
    return [{'id': c[0], 'nome': c[1], 'revelada': c[2]} for c in cur.fetchall()]


def agrupar_indicacoes(cur, categoria_id):
    """Agrupa as indicações de uma categoria e conta quantas vezes cada pessoa foi citada."""
    cur.execute('SELECT texto FROM premio_indicacoes WHERE categoria_id = %s', (categoria_id,))
    textos = [t[0] for t in cur.fetchall()]
    cur.execute('SELECT variante, nome_final FROM premio_apelidos WHERE categoria_id = %s', (categoria_id,))
    apelidos = dict(cur.fetchall())
    return agrupar_textos(textos, apelidos)


def agrupar_textos(textos, apelidos):
    grupos = defaultdict(lambda: {'total': 0, 'grafias': Counter(), 'nome_final': None})
    for texto in textos:
        norm = normalizar(texto)
        if not norm:
            continue
        nome_final = apelidos.get(norm)
        chave = normalizar(nome_final) if nome_final else norm
        g = grupos[chave]
        g['total'] += 1
        g['grafias'][texto.strip()] += 1
        if nome_final:
            g['nome_final'] = nome_final

    lista = []
    for chave, g in grupos.items():
        nome = g['nome_final'] or g['grafias'].most_common(1)[0][0]
        lista.append({
            'chave': chave,
            'nome': nome,
            'total': g['total'],
            'grafias': g['grafias'].most_common(),
            'juntado': g['nome_final'] is not None,
            'parecidos': [],
        })
    lista.sort(key=lambda g: (-g['total'], g['nome'].lower()))

    # Sugere nomes parecidos (ex.: "juh" e "julia", "juli" e "julia") para o admin juntar
    for g in lista:
        for outro in lista:
            if outro is g:
                continue
            a, b = g['chave'], outro['chave']
            curto = min(a, b, key=len)
            parecido = difflib.SequenceMatcher(None, a, b).ratio() >= 0.7
            # Apelido curto que começa igual ("juh" / "julia")
            prefixo = len(curto) <= 4 and a[:2] == b[:2]
            if parecido or prefixo:
                g['parecidos'].append(outro['nome'])
    return lista, len(textos)


# ==========================================
# PÁGINA PÚBLICA
# ==========================================

@premios_bp.route('/premios', methods=['GET', 'POST'])
def premios():
    conn = conectar()
    cur = conn.cursor()
    try:
        etapa = pegar_etapa(cur)
        categorias = pegar_categorias(cur)
        usuario_id = session.get('usuario_id')
        votante = pegar_votante()

        if request.method == 'POST':
            if etapa == 'indicacoes':
                # Tudo numa consulta só para salvar e outra para apagar os campos deixados em branco
                salvar, apagar = [], []
                for cat in categorias:
                    texto = (request.form.get(f'cat_{cat["id"]}') or '').strip()[:80]
                    if texto:
                        salvar.append((cat['id'], usuario_id, votante, texto))
                    else:
                        apagar.append(cat['id'])
                if salvar:
                    execute_values(cur, '''
                        INSERT INTO premio_indicacoes (categoria_id, usuario_id, votante, texto) VALUES %s
                        ON CONFLICT (categoria_id, votante) DO UPDATE SET texto = EXCLUDED.texto, criado_em = NOW()
                    ''', salvar)
                if apagar:
                    cur.execute('DELETE FROM premio_indicacoes WHERE votante = %s AND categoria_id = ANY(%s)',
                                (votante, apagar))
                conn.commit()
                flash('Indicações salvas! Você pode voltar e mudar até a etapa 1 fechar.')
            elif etapa == 'votacao':
                cur.execute('SELECT id, categoria_id FROM premio_finalistas')
                finalista_da_categoria = {f_id: cat_id for f_id, cat_id in cur.fetchall()}
                votos = []
                for cat in categorias:
                    escolhido = request.form.get(f'cat_{cat["id"]}') or ''
                    if escolhido.isdigit() and finalista_da_categoria.get(int(escolhido)) == cat['id']:
                        votos.append((cat['id'], int(escolhido), usuario_id, votante))
                if votos:
                    execute_values(cur, '''
                        INSERT INTO premio_votos (categoria_id, finalista_id, usuario_id, votante) VALUES %s
                        ON CONFLICT (categoria_id, votante) DO UPDATE SET finalista_id = EXCLUDED.finalista_id, criado_em = NOW()
                    ''', votos)
                conn.commit()
                flash('Votos salvos! Você pode mudar seu voto até a votação fechar.')
            return redirect(url_for('premios_bp.premios'))

        # Respostas que a pessoa já deu (para preencher o formulário)
        minhas = {}
        if etapa == 'indicacoes':
            cur.execute('SELECT categoria_id, texto FROM premio_indicacoes WHERE votante = %s', (votante,))
            minhas = dict(cur.fetchall())
        elif etapa == 'votacao':
            cur.execute('SELECT categoria_id, finalista_id FROM premio_votos WHERE votante = %s', (votante,))
            minhas = dict(cur.fetchall())

        finalistas = defaultdict(list)
        if etapa == 'votacao':
            cur.execute('SELECT id, categoria_id, nome FROM premio_finalistas ORDER BY nome')
            for f_id, cat_id, nome in cur.fetchall():
                finalistas[cat_id].append({'id': f_id, 'nome': nome})

        vencedores = calcular_vencedores(cur, [c for c in categorias if c['revelada']])

        return render_template('EVENTO/premios.html', etapa=etapa, categorias=categorias,
                               minhas=minhas, finalistas=finalistas, vencedores=vencedores)
    finally:
        conn.close()


def contar_votos(cur):
    """Uma consulta só: {categoria_id: [(finalista_id, nome, citacoes, votos), ...]} do mais votado ao menos."""
    cur.execute('''
        SELECT f.categoria_id, f.id, f.nome, f.citacoes, COUNT(v.id) AS votos
        FROM premio_finalistas f
        LEFT JOIN premio_votos v ON v.finalista_id = f.id
        GROUP BY f.id
        ORDER BY votos DESC, f.citacoes DESC, f.nome
    ''')
    por_categoria = defaultdict(list)
    for cat_id, f_id, nome, citacoes, votos in cur.fetchall():
        por_categoria[cat_id].append({'id': f_id, 'nome': nome, 'citacoes': citacoes, 'votos': votos})
    return por_categoria


def calcular_vencedores(cur, categorias):
    """Para cada categoria, devolve o(s) finalista(s) com mais votos (empate mostra todos)."""
    if not categorias:
        return []
    votos = contar_votos(cur)
    resultado = []
    for cat in categorias:
        linhas = votos.get(cat['id'], [])
        if not linhas or linhas[0]['votos'] == 0:
            continue
        topo = linhas[0]['votos']
        resultado.append({'categoria': cat['nome'], 'nomes': [f['nome'] for f in linhas if f['votos'] == topo]})
    return resultado


# ==========================================
# PAINEL ADMIN
# ==========================================

@premios_bp.route('/admin/premios')
def admin_premios():
    if not eh_admin():
        return redirect('/')
    conn = conectar()
    cur = conn.cursor()
    try:
        etapa = pegar_etapa(cur)
        categorias = pegar_categorias(cur)

        cur.execute('''SELECT (SELECT COUNT(DISTINCT votante) FROM premio_indicacoes),
                              (SELECT COUNT(DISTINCT votante) FROM premio_votos)''')
        pessoas_indicaram, pessoas_votaram = cur.fetchone()

        # Poucas consultas para tudo (antes eram 2 por categoria)
        textos = defaultdict(list)
        cur.execute('SELECT categoria_id, texto FROM premio_indicacoes')
        for cat_id, texto in cur.fetchall():
            textos[cat_id].append(texto)
        apelidos = defaultdict(dict)
        cur.execute('SELECT categoria_id, variante, nome_final FROM premio_apelidos')
        for cat_id, variante, nome_final in cur.fetchall():
            apelidos[cat_id][variante] = nome_final
        votos = contar_votos(cur)

        for cat in categorias:
            cat['grupos'], cat['total_indicacoes'] = agrupar_textos(textos[cat['id']], apelidos[cat['id']])
            cat['finalistas'] = votos.get(cat['id'], [])
            cat['total_votos'] = sum(f['votos'] for f in cat['finalistas'])
            nomes_finalistas = {normalizar(f['nome']) for f in cat['finalistas']}
            for g in cat['grupos']:
                g['eh_finalista'] = g['chave'] in nomes_finalistas

        return render_template('ADMINISTRACAO/premios_admin.html', etapa=etapa, etapas=ETAPAS,
                               categorias=categorias, pessoas_indicaram=pessoas_indicaram,
                               pessoas_votaram=pessoas_votaram)
    finally:
        conn.close()


@premios_bp.route('/admin/premios/acao', methods=['POST'])
def admin_premios_acao():
    if not eh_admin():
        return redirect('/')
    acao = request.form.get('acao')
    cat_id = request.form.get('categoria_id', type=int)
    ancora = f'#cat-{cat_id}' if cat_id else ''

    conn = conectar()
    cur = conn.cursor()
    try:
        if acao == 'etapa':
            nova = request.form.get('etapa')
            if nova in ETAPAS:
                cur.execute("UPDATE premio_config SET valor = %s WHERE chave = 'etapa'", (nova,))

        elif acao == 'juntar':
            # Junta vários nomes (ex.: "Juh", "Juli") num só ("Julia")
            nome_final = (request.form.get('nome_final') or '').strip()
            chaves = request.form.getlist('chaves')
            if nome_final and chaves:
                grupos, _ = agrupar_indicacoes(cur, cat_id)
                for g in grupos:
                    if g['chave'] in chaves:
                        for grafia, _qtd in g['grafias']:
                            cur.execute('''
                                INSERT INTO premio_apelidos (categoria_id, variante, nome_final) VALUES (%s, %s, %s)
                                ON CONFLICT (categoria_id, variante) DO UPDATE SET nome_final = EXCLUDED.nome_final
                            ''', (cat_id, normalizar(grafia), nome_final))
            elif not nome_final:
                flash('Escreva o nome que vai ficar para juntar os selecionados.')

        elif acao == 'separar':
            # Desfaz uma junção
            chave = request.form.get('chave')
            cur.execute('SELECT variante, nome_final FROM premio_apelidos WHERE categoria_id = %s', (cat_id,))
            for variante, nome_final in cur.fetchall():
                if normalizar(nome_final) == chave:
                    cur.execute('DELETE FROM premio_apelidos WHERE categoria_id = %s AND variante = %s', (cat_id, variante))

        elif acao == 'add_finalista':
            nome = (request.form.get('nome') or '').strip()
            citacoes = request.form.get('citacoes', type=int) or 0
            if nome:
                cur.execute('SELECT nome FROM premio_finalistas WHERE categoria_id = %s', (cat_id,))
                if normalizar(nome) not in {normalizar(n[0]) for n in cur.fetchall()}:
                    cur.execute('INSERT INTO premio_finalistas (categoria_id, nome, citacoes) VALUES (%s, %s, %s)',
                                (cat_id, nome, citacoes))

        elif acao == 'top_n':
            n = max(1, min(request.form.get('n', type=int) or 3, 10))
            grupos, _ = agrupar_indicacoes(cur, cat_id)
            cur.execute('SELECT COUNT(*) FROM premio_votos WHERE categoria_id = %s', (cat_id,))
            if cur.fetchone()[0] > 0:
                flash('Essa categoria já tem votos. Remova os finalistas um por um se quiser mudar.')
            else:
                cur.execute('DELETE FROM premio_finalistas WHERE categoria_id = %s', (cat_id,))
                for g in grupos[:n]:
                    cur.execute('INSERT INTO premio_finalistas (categoria_id, nome, citacoes) VALUES (%s, %s, %s)',
                                (cat_id, g['nome'], g['total']))

        elif acao == 'remover_finalista':
            cur.execute('DELETE FROM premio_finalistas WHERE id = %s AND categoria_id = %s',
                        (request.form.get('finalista_id', type=int), cat_id))

        elif acao == 'revelar':
            cur.execute('UPDATE premio_categorias SET revelada = NOT revelada WHERE id = %s', (cat_id,))

        elif acao == 'add_categoria':
            nome = (request.form.get('nome') or '').strip()
            if nome:
                cur.execute('INSERT INTO premio_categorias (nome, ordem) VALUES (%s, (SELECT COALESCE(MAX(ordem), 0) + 1 FROM premio_categorias))', (nome,))

        elif acao == 'zerar':
            # Apaga indicações, apelidos, finalistas e votos; mantém as categorias e fecha a votação
            if request.form.get('confirmacao', '').strip().upper() == 'ZERAR':
                cur.execute('DELETE FROM premio_votos')
                cur.execute('DELETE FROM premio_finalistas')
                cur.execute('DELETE FROM premio_apelidos')
                cur.execute('DELETE FROM premio_indicacoes')
                cur.execute('UPDATE premio_categorias SET revelada = FALSE')
                cur.execute("UPDATE premio_config SET valor = 'fechada' WHERE chave = 'etapa'")
                flash('Votação zerada: indicações, finalistas e votos apagados. A etapa voltou para Fechada.')
            else:
                flash('Para zerar, digite ZERAR na caixa de confirmação.')

        elif acao == 'remover_categoria':
            cur.execute('DELETE FROM premio_categorias WHERE id = %s', (cat_id,))
            ancora = ''

        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('premios_bp.admin_premios') + ancora)
