"""
Configurações secretas do site. NUNCA escreva senhas aqui.

No Render: Settings > Environment > adicione DATABASE_URL e SECRET_KEY.
No computador: crie um arquivo .env (copie o .env.example) com esses valores.
"""
import os
import secrets

try:
    from dotenv import load_dotenv
    load_dotenv()  # Lê o arquivo .env quando estiver rodando no computador
except ImportError:
    pass

URL_BANCO = os.environ.get('DATABASE_URL')
if not URL_BANCO:
    raise RuntimeError('Falta a variável DATABASE_URL (endereço do banco Neon). Veja o .env.example.')

# Chave que protege o login. Se faltar, gera uma aleatória (todo mundo é deslogado quando o servidor reinicia).
SECRET_KEY = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
