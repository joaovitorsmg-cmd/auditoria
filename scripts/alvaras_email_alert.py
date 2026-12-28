#!/usr/bin/env python3
"""
Alertas automáticos de renovação de alvarás e licenças — Agroquima.
Roda via GitHub Actions diariamente (segunda a sexta, 8h BRT).
Envia e-mail somente quando há itens OBRIGATÓRIOS com renovação pendente.

Secrets necessários no repositório (Settings → Secrets → Actions):
  SUPABASE_KEY — service role key do Supabase (bypassa RLS, obrigatório)
  SMTP_USER    — e-mail remetente (ex: alerta@agroquima.com.br)
  SMTP_PASS    — senha ou app password do e-mail remetente
  SMTP_HOST    — (opcional) servidor SMTP; padrão: mail.agroquima.com.br
  SMTP_PORT    — (opcional) porta SMTP; padrão: 587
"""

import json
import os
import smtplib
import unicodedata
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.request import Request, urlopen

# ─── Prazos de renovação (em dias antes do vencimento) ─────────────────────
PRAZO_RENOVACAO = {
    'ALVARA MUNICIPAL (PREFEITURA)': 30,
    'ALVARA DO CORPO DE BOMBEIROS': 90,
    'LICENCA SECRETARIA DE MEIO AMBIENTE': 120,
    'REGISTROS CREA/RT': 30,
    'REGISTROS CRMV/RT': 30,
    'LICENCA ESTADUAL PARA HERBICIDAS': 90,
    'LICENCA ESTADUAL PARA VACINAS': 60,
    'MAPA - SIPEAGRO': 30,
    'NUMERO OFICIAL DO IMOVEL': 30,
    'LICENCA IBAMA': 10,
    'REGISTRO CREA/PJ': 30,
    'REGISTRO CRMV/PJ': 30,
    'FILIACAO COLETA DE EMBALAGEM': 30,
    'LICENCA RENASEM': 120,
    'ALVARA SANITARIO': 30,
    'CERTIFICADO BRIGADA DE INCENDIO': 30,
    'CERTIDAO DE USO DO SOLO': 30,
    'LICENCA ESTADUAL PARA SEMENTES': 30,
    'OUTORGA DE AGUA': 90,
}

FILIAIS_EXCLUIDAS = {15, 18, 20, 26, 33, 39}
DOCS_SEM_COBRANCA = {'LICENCA ESTADUAL PARA SEMENTES'}

# ─── Destinatários ─────────────────────────────────────────────────────────
MAIN_TO = [
    'joao.mendes@agroquima.com.br',
    'fabio.ribeiro@agroquima.com.br',
    'carlos.poggian@agroquima.com.br',
    'guilherme.carvalho@agroquima.com.br',
]
# CC quando há licenças da região Norte
CC_NORTE = 'patrick.lima@agroquima.com.br'
# CC sempre (Norte e Sul)
CC_SEMPRE = 'gabriela.amorim@agroquima.com.br'

# ─── Supabase ──────────────────────────────────────────────────────────────
SUPABASE_URL = 'https://yeburvkopwbmnfcmthtz.supabase.co'
# Service role key vem do secret SUPABASE_KEY (server-side, bypassa RLS).
# Fallback para a anon key pública caso o secret não esteja configurado.
_ANON_KEY = (
    'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9'
    '.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InllYnVydmtvcHdibW5mY210aHR6'
    'Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTI2ODk5NDMsImV4cCI6MjEwODI2NTk0M30'
    '.3t-4Q8SM9XV0OdQLHktMUmKNItg1byBkyv0HGN3B-74'
)
SUPABASE_KEY = os.environ.get('SUPABASE_KEY') or _ANON_KEY


def norm(s):
    s = str(s or '').strip().upper()
    s = unicodedata.normalize('NFD', s)
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return ' '.join(s.split())


def fetch_overrides():
    url = f'{SUPABASE_URL}/rest/v1/alvaras_overrides?select=*'
    req = Request(url, headers={
        'apikey': SUPABASE_KEY,
        'Authorization': f'Bearer {SUPABASE_KEY}',
    })
    try:
        with urlopen(req, timeout=15) as r:
            rows = json.loads(r.read())
            # reg_id = chave; dataVencimento fica em data.dataVencimento
            result = {}
            for row in rows:
                rid = str(row.get('reg_id', ''))
                d = row.get('data') or {}
                if rid and d.get('dataVencimento'):
                    result[rid] = {'dataVencimento': d['dataVencimento']}
            return result
    except Exception as e:
        print(f'Aviso: não foi possível buscar overrides do Supabase: {e}')
        return {}


def calc_faixa(dias_para_vencer, dias_antes):
    if dias_para_vencer is None or dias_antes == 0:
        return None
    if dias_para_vencer < 0:
        return 'vencido'
    if dias_para_vencer <= dias_antes:
        return 'agora' if dias_para_vencer <= 30 else 'iniciar'
    if dias_para_vencer <= dias_antes + 30:
        return 'proximo'
    return None


def process_alerts():
    with open('alvaras-e-licencas/data/alvaras.json', encoding='utf-8') as f:
        raw = json.load(f)
    data = raw.get('activeDados', raw)
    overrides = fetch_overrides()
    today = date.today()

    branches = {b['id']: b for b in data.get('filiais', [])
                if b['id'] not in FILIAIS_EXCLUIDAS}

    alerts = []
    for r in data.get('registros', []):
        if not r.get('obrigatorio'):
            continue
        if r['filialId'] not in branches:
            continue

        doc_key_norm = norm(r.get('docKey', ''))
        if doc_key_norm in DOCS_SEM_COBRANCA:
            continue

        dias_antes = PRAZO_RENOVACAO.get(doc_key_norm, 0)
        if dias_antes == 0:
            continue

        ov = overrides.get(r['id'], {})
        data_venc_str = ov.get('dataVencimento') or r.get('dataVencimento')

        dias_para_vencer = None
        if data_venc_str:
            try:
                venc = date.fromisoformat(str(data_venc_str))
                dias_para_vencer = (venc - today).days
            except ValueError:
                pass

        faixa = calc_faixa(dias_para_vencer, dias_antes)
        if faixa not in ('vencido', 'agora', 'iniciar'):
            continue

        branch = branches[r['filialId']]
        alerts.append({
            'filial': branch.get('sigla', '?'),
            'filial_nome': branch.get('nome', '?'),
            'regiao': (branch.get('regiao') or '?').upper(),
            'auditor': branch.get('auditor', '?'),
            'doc': r.get('docNome') or r.get('docKey', '?'),
            'vencimento': data_venc_str or '—',
            'dias': dias_para_vencer,
            'faixa': faixa,
        })

    alerts.sort(key=lambda x: (x['regiao'], x.get('dias') or 9999))
    return alerts


FAIXA_INFO = {
    'vencido': ('VENCIDO',          '#DC2626'),
    'agora':   ('Renovar agora (≤30d)', '#D97706'),
    'iniciar': ('Iniciar renovação', '#2563EB'),
    'proximo': ('Próximo',           '#6B7280'),
}


def dias_txt(dias):
    if dias is None:
        return '—'
    if dias < 0:
        return f'venceu há {-dias}d'
    return f'{dias}d'


def html_table(items):
    rows = ''
    for a in items:
        label, color = FAIXA_INFO.get(a['faixa'], (a['faixa'], '#6B7280'))
        rows += (
            f'<tr>'
            f'<td style="padding:7px 10px;font-weight:600;border-bottom:1px solid #F3F4F6">{a["filial"]}</td>'
            f'<td style="padding:7px 10px;border-bottom:1px solid #F3F4F6">{a["doc"]}</td>'
            f'<td style="padding:7px 10px;font-weight:600;color:{color};border-bottom:1px solid #F3F4F6">{label}</td>'
            f'<td style="padding:7px 10px;border-bottom:1px solid #F3F4F6">{a["vencimento"]}</td>'
            f'<td style="padding:7px 10px;font-weight:600;color:{color};border-bottom:1px solid #F3F4F6">{dias_txt(a["dias"])}</td>'
            f'<td style="padding:7px 10px;color:#6B7280;border-bottom:1px solid #F3F4F6">{a["auditor"]}</td>'
            f'</tr>'
        )
    return (
        '<table style="width:100%;border-collapse:collapse;font-size:13px">'
        '<thead><tr style="background:#F9FAFB">'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Filial</th>'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Documento</th>'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Faixa</th>'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Vencimento</th>'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Dias</th>'
        '<th style="padding:8px 10px;text-align:left;border-bottom:2px solid #E5E7EB;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#6B7280">Auditor</th>'
        '</tr></thead>'
        f'<tbody>{rows}</tbody>'
        '</table>'
    )


def build_html(alerts, today):
    norte = [a for a in alerts if a['regiao'] == 'NORTE']
    sul = [a for a in alerts if a['regiao'] == 'SUL']
    outros = [a for a in alerts if a['regiao'] not in ('NORTE', 'SUL')]

    def section(title, color, items):
        if not items:
            return ''
        return (
            f'<h3 style="color:{color};font-size:15px;margin:28px 0 10px;'
            f'padding-bottom:6px;border-bottom:2px solid {color}20">'
            f'{title} — {len(items)} item(s)</h3>'
            + html_table(items)
        )

    body = (
        section('🟡 Região Norte', '#D97706', norte)
        + section('🔵 Região Sul', '#2563EB', sul)
        + section('🌐 Outras Regiões', '#6B7280', outros)
    )

    return f"""<!DOCTYPE html><html lang="pt-BR"><body style="font-family:Inter,Arial,sans-serif;
max-width:960px;margin:0 auto;padding:24px;color:#111827;background:#fff">
  <div style="background:linear-gradient(135deg,#1e40af,#2563EB);color:#fff;
    padding:20px 24px;border-radius:10px;margin-bottom:24px">
    <h2 style="margin:0 0 4px;font-size:20px">⏳ Alerta de Renovação de Alvarás e Licenças</h2>
    <p style="margin:0;font-size:13px;opacity:.85">
      {today.strftime('%d/%m/%Y')} &nbsp;·&nbsp;
      <strong>{len(alerts)}</strong> item(s) obrigatório(s) com renovação pendente
    </p>
  </div>
  {body}
  <hr style="margin:28px 0;border:none;border-top:1px solid #E5E7EB">
  <p style="font-size:11px;color:#9CA3AF">
    Painel completo:
    <a href="https://auditoria.agroquima.com/alvaras-e-licencas/" style="color:#2563EB">
      auditoria.agroquima.com/alvaras-e-licencas
    </a>
    &nbsp;· Somente documentos marcados como obrigatórios são notificados.
    &nbsp;· Envio automático via GitHub Actions.
  </p>
</body></html>"""


def send_email(html_body, alerts, today):
    smtp_host = os.environ.get('SMTP_HOST') or 'mail.agroquima.com.br'
    smtp_port = int(os.environ.get('SMTP_PORT') or '587')
    smtp_user = os.environ['SMTP_USER']
    smtp_pass = os.environ['SMTP_PASS']

    has_norte = any(a['regiao'] == 'NORTE' for a in alerts)

    cc = [CC_SEMPRE]
    if has_norte:
        cc.append(CC_NORTE)

    total = len(alerts)
    subject = (
        f'[Agroquima] ⚠ Renovação de Alvarás — {total} pendente(s) · '
        f'{today.strftime("%d/%m/%Y")}'
    )

    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From'] = smtp_user
    msg['To'] = ', '.join(MAIN_TO)
    msg['Cc'] = ', '.join(cc)
    msg.attach(MIMEText(html_body, 'html', 'utf-8'))

    all_rcpt = MAIN_TO + cc
    # Porta 465 = SSL direto; demais = STARTTLS
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as s:
            s.login(smtp_user, smtp_pass)
            s.sendmail(smtp_user, all_rcpt, msg.as_string())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as s:
            s.ehlo()
            s.starttls()
            s.login(smtp_user, smtp_pass)
            s.sendmail(smtp_user, all_rcpt, msg.as_string())

    print(f'E-mail enviado para: {", ".join(all_rcpt)}')


def main():
    today = date.today()
    print(f'Data de verificação: {today}')

    alerts = process_alerts()
    print(f'Itens obrigatórios com renovação pendente: {len(alerts)}')

    if not alerts:
        print('Nenhum item pendente — e-mail não enviado.')
        return

    for a in alerts:
        print(f'  [{a["regiao"]}] {a["filial"]} | {a["doc"]} | {a["faixa"]} | vence: {a["vencimento"]}')

    smtp_user = os.environ.get('SMTP_USER', '')
    if not smtp_user:
        print('\nSMTP_USER não configurado — pulando envio (modo dry-run).')
        return

    html = build_html(alerts, today)
    send_email(html, alerts, today)
    print('Concluído.')


if __name__ == '__main__':
    main()
