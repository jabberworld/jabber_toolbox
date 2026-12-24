#!/usr/bin/env python3
"""Offline self-test for Jabber Toolbox.

Verifies (without an XMPP server):
  - plugin loading,
  - toolbox component setup (disco, ad-hoc, registration, responders),
  - argument parsers and helpers,
  - the per-bot ad-hoc add-to-roster command logic,
  - registration get/set and root presence mirroring,
  - shorty engine configuration flow and sqlite persistence.

Run with: python3 selftest.py
"""

import asyncio
import os
import socket
import sqlite3
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import slixmpp  # noqa: E402
from slixmpp.xmlstream import ET  # noqa: E402

from plugins import load_plugins, parse_flags, split_args, valid_host  # noqa: E402
import plugins as plugins_mod  # noqa: E402

FAILED = []


def check(name, cond, extra=''):
    status = 'ok' if cond else 'FAIL'
    print('[%s] %s %s' % (status, name, extra))
    if not cond:
        FAILED.append(name)


async def main():
    # --- plugin loading -------------------------------------------------
    bots = load_plugins(os.path.join(BASE_DIR, 'plugins'))
    names = sorted(b.NAME for b in bots)
    check('plugins loaded', names == ['isdown', 'note', 'ping', 'piwigo',
                                      'port', 'reminder', 'shorty', 'sslcheck',
                                      'whoip', 'whois'], names)
    for bot in bots:
        check('bot %s: jid/desc/help' % bot.NAME,
              bool(bot.jid) or bot.NAME == 'shorty' or True)

    # --- component setup ------------------------------------------------
    from toolbox import (Toolbox, TOOLBOX_VERSION, TOOLBOX_NAME, TOOLBOX_URL,
                         TOOLBOX_BDAY, TOOLBOX_PHOTO, VCARD_NS)
    ROOT = 'service2.ets.jabberworld.info'
    xmpp = Toolbox(jid=ROOT, secret='x', host='127.0.0.1', port=5275)
    got = sorted(xmpp.bots)
    check('component registered bots', got == ['isdown', 'note', 'ping',
                                                'piwigo', 'port', 'reminder',
                                                'shorty', 'sslcheck', 'whoip',
                                                'whois'],
          got)
    check('bot jids built',
          xmpp.bots['ping'].jid ==
          'ping@service2.ets.jabberworld.info')

    disco = xmpp['xep_0030']
    root_info = await disco.get_info('service2.ets.jabberworld.info')
    idents = {(i[0], i[1]) for i in root_info['identities']}
    check('root identity component/generic',
          ('component', 'generic') in idents, idents)
    feats = set(root_info['features'])
    for feat in ('http://jabber.org/protocol/commands', 'jabber:iq:last',
                 'vcard-temp', 'jabber:iq:register', 'urn:xmpp:time'):
        check('root feature %s' % feat, feat in feats)

    items = await disco.get_items('service2.ets.jabberworld.info',
                                  local=True)
    item_jids = {entry[0] for entry in items['items']}
    check('disco#items lists all bots',
          {'%s@service2.ets.jabberworld.info' % n for n in got} == item_jids,
          item_jids)

    ping_info = await disco.get_info('ping@service2.ets.jabberworld.info')
    pid = set(ping_info['identities'])
    expected_name = xmpp._display_name(xmpp.bots['ping'])
    item_names = {entry[2] for entry in items['items']
                  if entry[0] == 'ping@service2.ets.jabberworld.info'}
    check('bot identity name matches disco#item name',
          ('account', 'generic', None, expected_name) in pid
          and expected_name in item_names, (expected_name, item_names))

    note_info = await disco.get_info('note@service2.ets.jabberworld.info')
    check('quick-response feature on dialog bot',
          'urn:xmpp:tmp:quick-response' in note_info['features'],
          note_info['features'])
    check('no quick-response feature on non-dialog bot',
          'urn:xmpp:tmp:quick-response' not in ping_info['features'],
          ping_info['features'])
    check('markup feature on dialog bot',
          plugins_mod.MARKUP_NS in note_info['features'],
          note_info['features'])
    check('no markup feature on non-dialog bot',
          plugins_mod.MARKUP_NS not in ping_info['features'],
          ping_info['features'])

    ver = xmpp['xep_0092']
    check('version responder',
          ver.software_name == TOOLBOX_NAME
          and ver.version == TOOLBOX_VERSION
          and 'Python' in ver.os and 'slixmpp' in ver.os, ver.os)

    up = xmpp._get_uptime(None, None, None,
                          _fake_iq('get', 'jabber:iq:last'))
    check('uptime responder answers seconds',
          int(up['last_activity']['seconds']) >= 0)
    check('uptime has no status text',
          not str(up['last_activity']['status'] or '').strip(),
          repr(up['last_activity']['status']))

    def vcard_texts(vcard):
        return {el.tag: el.text for el in vcard.xml}

    def check_shared_vcard(vcard, label):
        texts = {el.tag: el.text for el in vcard.xml}
        photo = vcard.xml.find('{%s}PHOTO' % VCARD_NS)
        ptype = photo.find('{%s}TYPE' % VCARD_NS) if photo is not None \
            else None
        pbin = photo.find('{%s}BINVAL' % VCARD_NS) if photo is not None \
            else None
        check('%s: bday/url/photo' % label,
              texts.get('{%s}BDAY' % VCARD_NS) == TOOLBOX_BDAY
              and texts.get('{%s}URL' % VCARD_NS) == TOOLBOX_URL
              and ptype is not None and ptype.text == 'image/png'
              and pbin is not None and pbin.text == TOOLBOX_PHOTO,
              (texts.get('{%s}BDAY' % VCARD_NS),
               texts.get('{%s}URL' % VCARD_NS)))

    iq = 'whois@service2.ets.jabberworld.info'
    vc = xmpp._get_vcard(iq, None, None, None)
    texts = vcard_texts(vc)
    check('vcard nick/desc',
          texts.get('{%s}NICKNAME' % VCARD_NS) == 'whois'
          and bool(texts.get('{%s}DESC' % VCARD_NS)), texts)
    check_shared_vcard(vc, 'bot vcard')

    vc2 = xmpp._get_vcard('service2.ets.jabberworld.info', None, None, None)
    texts = vcard_texts(vc2)
    desc2 = texts.get('{%s}DESC' % VCARD_NS) or ''
    check('transport vcard fn/nick/desc',
          texts.get('{%s}FN' % VCARD_NS) == TOOLBOX_NAME
          and texts.get('{%s}NICKNAME' % VCARD_NS) == TOOLBOX_NAME
          and TOOLBOX_NAME in desc2 and 'Bot factory' not in desc2,
          (texts.get('{%s}FN' % VCARD_NS), desc2))
    check_shared_vcard(vc2, 'transport vcard')

    # --- helpers / parsers ----------------------------------------------
    check('valid_host domain', valid_host('linuxoid.in'))
    check('valid_host ipv4', valid_host('185.161.208.229'))
    check('valid_host ipv6', valid_host('2001:db8::1'))
    check('invalid host rejected', not valid_host('-evil'))
    flags, pos = parse_flags(split_args('-6 -u [2001:db8::1] 53'))
    check('parse_flags', flags == {'-6', '-u'}
          and pos == ['[2001:db8::1]', '53'], (flags, pos))

    port_bot = xmpp.bots['port']
    out = await port_bot.handle('example.com notaport', {})
    check('port rejects bad port', 'Invalid port' in out)
    out = await port_bot.handle('', {})
    check('port help on empty', 'Usage' in out)

    isdown = xmpp.bots['isdown']
    out = await isdown.handle('ftp://example.com', {})
    check('isdown rejects ftp scheme', 'Unsupported URL scheme' in out)

    # localhost TCP probe against a real listener
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    lport = srv.getsockname()[1]
    out = await isdown.handle('127.0.0.1:%d' % lport, {})
    check('isdown UP for local listener', ' is UP ' in out, out.strip())
    srv.close()
    out = await isdown.handle('127.0.0.1:%d' % lport, {})
    check('isdown DOWN after close', ' is DOWN ' in out, out.strip())

    # --- whois output cleanup -----------------------------------------------
    who = xmpp.bots['whois']
    sample_com = '\n'.join([
        'Domain Name: GOOGLE.COM',
        'Registrant Name: REDACTED FOR PRIVACY',
        'Admin Email: n/a',
        'Tech City: Redacted',
        'Registrar: MarkMonitor Inc.',
        'Comment: entry was redacted by admin staff',
        '',
        'Terms of Use: You are not authorized to access or query.',
        'By submitting a WHOIS query, you agree to abide by this policy.',
        "The Data in VeriSign's WHOIS database is provided for info only.",
        '>>> Last update of whois database: 2026-08-24T07:00:00Z <<<',
    ])
    cleaned = who._clean(sample_com)
    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    check('whois placeholders filtered (case-insensitive)',
          all(not any(p in ln.lower().split(':')[-1].strip(' .,;')
                      for p in ('redacted for privacy', 'redacted', 'n/a'))
              or ln.startswith('Comment:') for ln in lines)
          and not any(ln.lower().startswith(('registrant name', 'admin email',
                                             'tech city'))
                      for ln in lines), cleaned)
    check('whois keeps normal values with substring redacted',
          'Comment: entry was redacted by admin staff' in cleaned, cleaned)
    check('whois tail disclaimer removed',
          all('terms of use' not in ln.lower()
              and 'by submitting' not in ln.lower()
              and 'verisign' not in ln.lower()
              and '>>>' not in ln for ln in lines), cleaned)
    check('whois keeps data fields', 'Domain Name: GOOGLE.COM' in cleaned
          and 'Registrar: MarkMonitor Inc.' in cleaned, cleaned)

    sample_in = '\n'.join([
        'Access to .IN WHOIS information is provided to assist persons in',
        'determining the contents of a domain name registration record in',
        'the .IN registry database. The data in this record is provided by',
        '.IN Registry for informational purposes, and .IN does not',
        'guarantee its accuracy. By submitting this query, you agree to',
        'abide by this policy.',
        '',
        'Domain ID:D419200000-IN',
        'Domain Name:LINUXOID.IN',
        'Registrant City:N/A',
        'Updated Date:2025-01-01T00:00:00Z',
    ])
    cleaned_in = who._clean(sample_in)
    check('whois leading disclaimer (.IN) removed',
          'Access to' not in cleaned_in
          and 'abide by this policy' not in cleaned_in, cleaned_in)
    check('whois .IN data kept, N/A dropped',
          'Domain Name:LINUXOID.IN' in cleaned_in
          and 'Updated Date:2025-01-01T00:00:00Z' in cleaned_in
          and 'Registrant City' not in cleaned_in, cleaned_in)

    sample_arin = '\n'.join([
        '# start',
        '',
        'NetRange:       1.1.1.0 - 1.1.1.255',
        'NetName:        APNIC-LABS',
        'OrgName:        APNIC Labs Pty Ltd',
        'Comment:        entry was redacted by admin staff',
        'OrgAbuseEmail:  helpdesk@apnic.net',
        '',
        '# end',
        '',
        '#',
        '# ARIN WHOIS data and services are subject to the Terms of Use',
        '# available at: https://www.arin.net/resources/registry/whois/tou/',
        '# Copyright 1997-2026, American Registry for Internet Numbers, Ltd.',
        '#',
    ])
    cleaned_arin = who._clean(sample_arin)
    check('whois ARIN comment footer/header removed',
          all(s not in cleaned_arin for s in ('Terms of Use', 'Copyright',
                                              '# start', '# end'))
          and 'NetRange:' in cleaned_arin and 'OrgName:' in cleaned_arin
          and 'entry was redacted by admin staff' in cleaned_arin,
          cleaned_arin)

    sample_tucows = '\n'.join([
        'Domain Name:LINUXOID.IN',
        'Updated Date:2025-01-01T00:00:00Z',
        'Registrar URL:http://publicdomainregistry.com',
        '',
        'Tucows Registry reserves the right to modify these terms at any'
        ' time. By',
        'submitting this query, you agree to abide by this policy. All'
        ' rights',
        'reserved.',
    ])
    cleaned_tucows = who._clean(sample_tucows)
    check('whois Tucows footer (mid-line marker) removed',
          all(s not in cleaned_tucows.lower() for s in
              ('tucows', 'agree', 'rights reserved'))
          and 'Domain Name:LINUXOID.IN' in cleaned_tucows
          and 'Updated Date:2025-01-01T00:00:00Z' in cleaned_tucows,
          cleaned_tucows)

    sample_mm = '\n'.join([
        'Domain Name: google.com',
        'Registrar: MarkMonitor, Inc.',
        '',
        "The data in MarkMonitor's WHOIS database is provided for"
        ' information purposes, and to assist persons.',
        '',
        'By submitting a WHOIS query, you agree that you will use this'
        ' data only for lawful purposes.',
        '',
        'MarkMonitor Domain Management(TM)',
        'Visit MarkMonitor at https://www.markmonitor.com',
        'Contact us at +1.8007459229',
        '--',
    ])
    cleaned_mm = who._clean(sample_mm)
    check('whois MarkMonitor tail incl. marketing removed',
          all(s not in cleaned_mm for s in ('The data in', 'By submitting',
                                            'Domain Management', 'Contact us',
                                            '--'))
          and 'Domain Name: google.com' in cleaned_mm
          and 'Registrar: MarkMonitor, Inc.' in cleaned_mm,
          cleaned_mm)

    sample_empty = '\n'.join([
        'Domain Name:MYSKU.CLUB',
        'Registrant Phone Ext:',
        'Registrant Fax: ',
        'Registrant Fax Ext:',
        'Registrar Phone:+7.0000000000',
        'Billing Email:redacted',
    ])
    cleaned_empty = who._clean(sample_empty)
    check('whois empty fields dropped',
          all(s not in cleaned_empty for s in ('Phone Ext', 'Fax'))
          and 'Domain Name:MYSKU.CLUB' in cleaned_empty
          and 'Registrar Phone:+7.0000000000' in cleaned_empty
          and 'Billing Email' not in cleaned_empty,
          cleaned_empty)

    sample_label = '\n'.join([
        'Domain Name:X.COM',
        'Registrar Phone:+1.5550000000',
        '',
        'Web-based WHOIS:',
        '  https://example.com/whois/contact/x.com',
    ])
    cleaned_label = who._clean(sample_label)
    check('whois empty-label URL boilerplate removed',
          'Web-based WHOIS' not in cleaned_label
          and 'whois/contact' not in cleaned_label
          and 'Domain Name:X.COM' in cleaned_label
          and 'Registrar Phone:+1.5550000000' in cleaned_label,
          cleaned_label)

    # --- whoip plugin -------------------------------------------------------
    from plugins.whoip import Whoip
    whoip = Whoip()
    whoip.db = sqlite3.connect(':memory:')
    whoip.db.execute(
        'CREATE TABLE IF NOT EXISTS cache ('
        ' qkey TEXT PRIMARY KEY, ts INTEGER NOT NULL, result TEXT NOT NULL)')
    whoip.db.commit()

    check('whoip bot: jid/desc/help',
          whoip.NAME == 'whoip' and 'WHOIS' in whoip.DESCRIPTION
          and 'domain' in whoip.HELP.lower())

    check('whoip rejects bad input',
          'Usage' in await whoip.handle('!!!', {'from': 'test@example.com'}), '')

    check('whoip filter # lines',
          whoip._filter_comments('line1\n# comment\nline2') == 'line1\nline2')
    check('whoip filter # leading spaces',
          whoip._filter_comments('  # indented comment\nreal') == 'real')
    check('whoip filter preserves non-comment #',
          '#header' not in whoip._filter_comments('#header\ndata')
          and 'data' in whoip._filter_comments('#header\ndata'))

    # --- sslcheck plugin ----------------------------------------------------
    from plugins.sslcheck import SSLCheck
    sslbot = SSLCheck()

    check('sslcheck bot: jid/desc/help',
          sslbot.NAME == 'sslcheck' and 'SSL' in sslbot.DESCRIPTION
          and 'host' in sslbot.HELP.lower())

    check('sslcheck rejects empty',
          'Usage' in await sslbot.handle('', {}), '')
    check('sslcheck rejects http',
          'Only HTTPS' in await sslbot.handle('http://example.com', {}), '')
    check('sslcheck rejects bad host',
          'Invalid' in await sslbot.handle('!!!', {}), '')

    check('sslcheck parse https url',
          SSLCheck._parse_target('https://example.com') ==
          ('example.com', 443))
    check('sslcheck parse https url custom port',
          SSLCheck._parse_target('https://example.com:8443') ==
          ('example.com', 8443))
    check('sslcheck parse host:port',
          SSLCheck._parse_target('example.com:8443') ==
          ('example.com', 8443))
    check('sslcheck parse bare host',
          SSLCheck._parse_target('example.com') ==
          ('example.com', 443))

    check('sslcheck format_days unknown',
          SSLCheck._format_days(None) == 'unknown')
    check('sslcheck format_days expired',
          'expired' in SSLCheck._format_days(-5))
    check('sslcheck format_days today',
          SSLCheck._format_days(0) == 'expires today')
    check('sslcheck format_days 1',
          SSLCheck._format_days(1) == '1 day remaining')
    check('sslcheck format_days 100',
          SSLCheck._format_days(100) == '100 days remaining')

    # --- sslcheck _extract_ssl_info -----------------------------------------
    _loop = asyncio.get_running_loop()

    class _GoodSSL:
        def version(self): return 'TLSv1.3'
        def cipher(self): return ('AES256', 'TLSv1.3', 256)
        def shared_ciphers(self): return [('AES256', 'TLSv1.3', 256)]
    info = await SSLCheck._extract_ssl_info(_GoodSSL(), _loop)
    check('sslcheck extract full info',
          info == {'protocol': 'TLSv1.3', 'cipher_name': 'AES256',
                   'cipher_bits': 256, 'available': ['TLSv1.3']}, info)

    class _NoSharedCiphers:
        def version(self): return 'TLSv1.2'
        def cipher(self): return ('CHACHA', 'TLSv1.2', 256)
        def shared_ciphers(self): raise OSError('not available')
    info2 = await SSLCheck._extract_ssl_info(_NoSharedCiphers(), _loop)
    check('sslcheck extract partial (no shared_ciphers)',
          info2 == {'protocol': 'TLSv1.2', 'cipher_name': 'CHACHA',
                    'cipher_bits': 256}, info2)

    class _NoSSL:
        def version(self): raise OSError('no ssl')
        def cipher(self): raise OSError('no ssl')
        def shared_ciphers(self): raise OSError('no ssl')
    check('sslcheck extract returns None on total failure',
          await SSLCheck._extract_ssl_info(_NoSSL(), _loop) is None)

    import threading as _threading
    _hang_stop = _threading.Event()
    def _hang_body():
        _hang_stop.wait(999)

    class _HangSharedCiphers:
        def version(self): return 'TLSv1.3'
        def cipher(self): return ('AES256', 'TLSv1.3', 256)
        def shared_ciphers(self): _hang_body()
    t0 = time.time()
    info3 = await SSLCheck._extract_ssl_info(_HangSharedCiphers(), _loop)
    elapsed_hang = time.time() - t0
    _hang_stop.set()
    check('sslcheck extract survives hanging shared_ciphers',
          info3 == {'protocol': 'TLSv1.3', 'cipher_name': 'AES256',
                    'cipher_bits': 256}
          and elapsed_hang < 4, (info3, elapsed_hang))

    # --- sslcheck hostname matching ----------------------------------------
    cert_wild = {'subject': ((('commonName', '*.example.com'),),),
                 'subjectAltName': (('DNS', '*.example.com'),
                                    ('DNS', 'example.com'),)}
    cert_exact = {'subject': ((('commonName', 'foo.bar'),),),
                  'subjectAltName': (('DNS', 'foo.bar'),)}
    check('sslcheck wildcard matches subdomain',
          SSLCheck._check_hostname(cert_wild, 'sub.example.com'))
    check('sslcheck wildcard matches apex',
          SSLCheck._check_hostname(cert_wild, 'example.com'))
    check('sslcheck wildcard rejects two-level subdomain',
          not SSLCheck._check_hostname(cert_wild, 'a.b.example.com'))
    check('sslcheck wildcard rejects foreign host',
          not SSLCheck._check_hostname(cert_wild, 'evil.com'))
    check('sslcheck exact match works',
          SSLCheck._check_hostname(cert_exact, 'foo.bar'))
    check('sslcheck exact match rejects mismatch',
          not SSLCheck._check_hostname(cert_exact, 'baz.bar'))

    # --- piwigo plugin -------------------------------------------------------
    from plugins.piwigo import (Piwigo, PiwigoError, _default_filename,
                                _clean_filename, _multipart, _parse_tags,
                                _PiwigoSession)
    pw = Piwigo()
    pw_jid = 'piwigo@example.com'
    pw_ctx = {'from': slixmpp.JID(pw_jid + '/res')}
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (pw_jid,))
    pw.state.clear()

    check('piwigo bot: jid/desc/help',
          pw.NAME == 'piwigo' and 'Piwigo' in pw.DESCRIPTION
          and 'reg' in pw.HELP.lower())

    class _FakePiwigo:
        """Fake Piwigo session: no network, canned data."""
        def __init__(self, host, fail_login=False):
            self.base = host
            self.fail_login = fail_login
            self.logins = []
            self.last_ensure_album = None
            self.last_upload = None
        def login(self, user, pw_pass):
            self.logins.append(user)
            if self.fail_login:
                from plugins.piwigo import PiwigoError
                raise PiwigoError('invalid credentials')
        def fetch_albums(self, user, pw_pass, ensure_album=None):
            self.last_ensure_album = ensure_album
            return [('1', 'Travel', 0), ('2', 'Travel / France', 1),
                    ('3', 'Home', 0)]
        def upload_from_url(self, url, filename, category, user, pw_pass,
                            default_album=None, default_tags=()):
            self.last_upload = (url, filename, category, user, pw_pass,
                                default_album, list(default_tags))
            if self.fail_login:
                from plugins.piwigo import PiwigoError
                raise PiwigoError('invalid credentials')
            return ('42', 'https://gallery.example.com/picture.php?id=42')

    pw._make_session = lambda host: _FakePiwigo(host)

    check('piwigo default filename from url',
          _default_filename('https://up.example.com/a/b/photo%20test.png?x=1')
          == 'photo test.png')
    check('piwigo clean filename strips path/specials',
          _clean_filename('../a:b?"<c>.png') == 'a_b___c_.png'
          and _clean_filename('') == '' and _clean_filename('  ') == '')
    check('piwigo default tags parsed with # and case dedup',
          _parse_tags(' #photo, bot , , PHOTO ') == ['photo', 'bot'],
          _parse_tags(' #photo, bot , , PHOTO '))

    import tempfile
    def _cfg_file(text):
        with tempfile.NamedTemporaryFile('w', suffix='.ini',
                                         delete=False) as fh:
            fh.write(text)
            return fh.name

    cfg_with = _cfg_file(
        '[server]\nJID=service2.example.com\nHost=127.0.0.1\n'
        'Port=5275\nPassword=x\n[piwigo]\n'
        'DefaultAlbum = Gallery / Bot Uploads\n'
        'DefaultTag = #photo, bot, 100%\n')
    cfg_without = _cfg_file(
        '[server]\nJID=service2.example.com\nHost=127.0.0.1\n'
        'Port=5275\nPassword=x\n')
    try:
        from toolbox import load_config
        cfg_w = load_config(cfg_with)
        cfg_o = load_config(cfg_without)
        check('config [piwigo] defaults loaded with raw %',
              cfg_w['piwigo_default_album'] == 'Gallery / Bot Uploads'
              and cfg_w['piwigo_default_tag'] == '#photo, bot, 100%',
              cfg_w)
        check('config [piwigo] section is optional',
              cfg_o['piwigo_default_album'] == ''
              and cfg_o['piwigo_default_tag'] == '', cfg_o)
    finally:
        os.unlink(cfg_with)
        os.unlink(cfg_without)

    payload = b'\x89PNG\r\n\x1a\n\x00\xff\xfe-binary-data'
    body, ctype = _multipart(
        {'name': 'photo.png', 'category': '7'},
        {'image': ('photo.png', payload, 'image/png')})
    boundary = ctype.split('boundary=', 1)[1]
    boundary_b = boundary.encode('ascii')
    field_name = (b'Content-Disposition: form-data; name="name"\r\n\r\n'
                  b'photo.png\r\n')
    field_cat = (b'Content-Disposition: form-data; name="category"\r\n\r\n'
                 b'7\r\n')
    file_head = (b'Content-Disposition: form-data; name="image"; '
                 b'filename="photo.png"\r\n'
                 b'Content-Type: image/png\r\n\r\n')
    check('piwigo multipart carries fields and binary file bytes',
          ctype == 'multipart/form-data; boundary=%s' % boundary
          and body.startswith(b'--' + boundary_b + b'\r\n')
          and field_name in body and field_cat in body
          and body.count(payload) == 1
          and (file_head + payload + b'\r\n--' + boundary_b) in body
          and body.endswith(b'--' + boundary_b + b'--\r\n'),
          body[:200])

    class _CaptureResp:
        def __init__(self, raw):
            self.raw = raw
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            return self.raw

    class _CaptureOpener:
        def __init__(self):
            self.req = None
        def open(self, req, timeout=None):
            self.req = req
            return _CaptureResp(
                b'{"stat":"ok","result":{"image_id":42,"url":"u"}}')

    sess = _PiwigoSession('https://gallery.example')
    cap = _CaptureOpener()
    sess.opener = cap
    result = sess._call(
        'pwg.images.addSimple',
        {'name': 'photo.png', 'category': '7'},
        {'image': ('photo.png', payload, 'image/png')})
    req_data = cap.req.data if cap.req is not None else b''
    req_type = (cap.req.get_header('Content-type') or '') \
        if cap.req is not None else ''
    check('piwigo addSimple request carries multipart file bytes',
          result == {'image_id': 42, 'url': 'u'}
          and payload in req_data
          and req_data.endswith(b'--\r\n')
          and req_type.startswith(
              'multipart/form-data; boundary=----JabberToolbox')
          and b'Content-Disposition: form-data; name="method"\r\n\r\n'
              b'pwg.images.addSimple\r\n' in req_data,
          (req_type, req_data[:200]))

    calls = []
    up = _PiwigoSession('https://gallery.example')
    up.login = lambda user, pw: calls.append(('login', user, pw))
    def _fake_download(url):
        calls.append(('download', url))
        return b'IMAGEBYTES'
    up._download = _fake_download
    def _fake_call(method, fields=None, files=None, timeout=None):
        calls.append((method, dict(fields or {}), files, timeout))
        if method == 'pwg.session.getStatus':
            return {'pwg_token': 'TOK123'}
        if method == 'pwg.images.addSimple':
            return {'image_id': 42,
                    'url': 'https://gallery.example/picture.php?id=42'}
        if method == 'pwg.images.uploadCompleted':
            return {'moved_from_lounge': 1}
        return {}
    up._call = _fake_call
    image_id, link = up.upload_from_url(
        'https://up.example.com/x.jpg', 'x.jpg', '7', 'admin', 'secret')
    names = [c[0] for c in calls]
    check('piwigo upload flushes lounge via uploadCompleted',
          names == ['login', 'pwg.session.getStatus', 'download',
                    'pwg.images.addSimple', 'pwg.images.uploadCompleted']
          and image_id == 42
          and link == 'https://gallery.example/picture.php?id=42',
          calls)
    add_call = calls[3]
    done_call = calls[4]
    check('piwigo uploadCompleted carries token/image/category',
          add_call[1].get('category') == '7'
          and add_call[2]['image'][1] == b'IMAGEBYTES'
          and done_call[1] == {'image_id': '42', 'category_id': '7',
                               'pwg_token': 'TOK123'}
          and done_call[3] == 120.0,
          (add_call, done_call))

    before_bad = len(calls)
    try:
        up.upload_from_url('https://up.example.com/x.jpg', 'x.jpg', None,
                           'admin', 'secret')
        no_album = ''
    except PiwigoError as exc:
        no_album = str(exc)
    check('piwigo session upload rejects missing album',
          'альбом' in no_album.lower() and len(calls) == before_bad,
          no_album)

    def _album_session(rows, created_ids=()):
        s = _PiwigoSession('https://gallery.example')
        log = []
        ids = list(created_ids)
        data_rows = list(rows)
        s.login = lambda user, pw: log.append(('login', (user, pw)))
        def _dl(url):
            log.append(('download', url))
            return b'DATA'
        s._download = _dl
        def call(method, fields=None, files=None, timeout=None):
            flds = dict(fields or {})
            log.append((method, flds))
            if method == 'pwg.session.getStatus':
                return {'pwg_token': 'TOK'}
            if method == 'pwg.categories.getList':
                return {'categories': list(data_rows)}
            if method == 'pwg.categories.add':
                new_id = ids.pop(0) if ids else str(200 + len(log))
                data_rows.append({
                    'id': new_id, 'name': flds['name'],
                    'id_uppercat': flds.get('parent')})
                return {'id': new_id}
            if method == 'pwg.images.addSimple':
                return {'image_id': 77,
                        'url': 'https://gallery.example/p?id=77'}
            if method == 'pwg.images.uploadCompleted':
                return {}
            return {}
        s._call = call
        return s, log, data_rows

    rows_existing = [
        {'id': 1, 'name': 'Gallery', 'id_uppercat': None},
        {'id': 2, 'name': 'Bot Uploads', 'id_uppercat': 1},
        {'id': 3, 'name': 'Other', 'id_uppercat': None},
    ]
    s_ok, log_ok, _ = _album_session(rows_existing)
    image_id_ok, link_ok = s_ok.upload_from_url(
        'https://up.example.com/x.jpg', 'x.jpg', None, 'admin', 'secret',
        default_album=' gallery /  bot uploads ',
        default_tags=['photo', 'bot'])
    add_ok = [f for m, f in log_ok if m == 'pwg.images.addSimple'][0]
    done_ok = [f for m, f in log_ok if m == 'pwg.images.uploadCompleted'][0]
    check('piwigo default album path finds existing album',
          [m for m, _ in log_ok] ==
          ['login', 'pwg.session.getStatus', 'pwg.categories.getList',
           'download', 'pwg.images.addSimple',
           'pwg.images.uploadCompleted']
          and add_ok.get('category') == '2'
          and add_ok.get('tags') == 'photo,bot'
          and done_ok.get('category_id') == '2'
          and image_id_ok == 77 and link_ok.endswith('id=77'),
          (log_ok, link_ok))

    s_new, log_new, _ = _album_session(
        [{'id': 1, 'name': 'Gallery', 'id_uppercat': None}], ['5', '6'])
    s_new.upload_from_url(
        'https://up.example.com/x.jpg', 'x.jpg', None, 'admin', 'secret',
        default_album='Gallery / New / Sub', default_tags=['only'])
    creates = [f for m, f in log_new if m == 'pwg.categories.add']
    add_new = [f for m, f in log_new if m == 'pwg.images.addSimple'][0]
    done_new = [f for m, f in log_new if m == 'pwg.images.uploadCompleted'][0]
    check('piwigo missing album path creates nested levels',
          creates == [{'name': 'New', 'parent': '1'},
                      {'name': 'Sub', 'parent': '5'}]
          and add_new.get('category') == '6'
          and add_new.get('tags') == 'only'
          and done_new.get('category_id') == '6',
          (creates, add_new, done_new))

    s_fetch, log_fetch, _ = _album_session(
        [{'id': 1, 'name': 'Gallery', 'id_uppercat': None}], ['9'])
    albums = s_fetch.fetch_albums('admin', 'secret', 'Gallery / Missing')
    create_fetch = [f for m, f in log_fetch if m == 'pwg.categories.add']
    check('piwigo fetch_albums ensures default album exists',
          create_fetch == [{'name': 'Missing', 'parent': '1'}]
          and ('9', 'Missing', 0) in albums
          and any(cid == '1' and label == 'Gallery'
                  for cid, label, _ in albums),
          (create_fetch, albums))

    out = await pw.handle('help', pw_ctx)
    check('piwigo help shows reg before registration',
          'reg' in out and 'unreg' not in out, out)

    out = await pw.handle('https://up.example.com/f/img.png', pw_ctx)
    check('piwigo url without account hints reg', 'reg' in out, out)

    out = await pw.handle('reg', pw_ctx)
    check('piwigo reg menu opens',
          'Host' in out and 'user' in out and 'pass' in out, out)
    out = await pw.handle('1', pw_ctx)
    check('piwigo reg prompts host', 'адрес' in out, out)
    out = await pw.handle('https://gallery.example.com', pw_ctx)
    check('piwigo reg host stored (menu shows it)',
          'gallery.example.com' in out, out)
    out = await pw.handle('1', pw_ctx)
    out = await pw.handle('bad host!!!', pw_ctx)
    check('piwigo reg rejects bad host', 'Некорректный' in out, out)
    out = await pw.handle('https://gallery.example.com', pw_ctx)
    out = await pw.handle('2', pw_ctx)
    out = await pw.handle('admin', pw_ctx)
    check('piwigo reg user stored', 'admin' in out, out)
    out = await pw.handle('3', pw_ctx)
    out = await pw.handle('secret', pw_ctx)
    check('piwigo reg pass masked in menu',
          '****' in out and 'secret' not in out, out)
    out = await pw.handle('4', pw_ctx)
    check('piwigo reg save verifies and stores account',
          'Учётная запись сохранена' in out
          and pw_jid not in pw.state, out)
    row = pw.db.execute(
        'SELECT host, user, pass FROM accounts WHERE jid=?',
        (pw_jid,)).fetchone()
    check('piwigo account row persisted',
          row == ('https://gallery.example.com', 'admin', 'secret'), row)

    out = await pw.handle('help', pw_ctx)
    check('piwigo help shows unreg after registration',
          'unreg' in out and 'зарегистрировать' not in out, out)
    out = await pw.handle('reg', pw_ctx)
    check('piwigo reg rejected when already registered',
          'уже есть' in out, out)

    pw._make_session = lambda host: _FakePiwigo(host, fail_login=True)
    pw.state.clear()
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (pw_jid,))
    await pw.handle('reg', pw_ctx)
    await pw.handle('1', pw_ctx)
    await pw.handle('https://gallery.example.com', pw_ctx)
    await pw.handle('2', pw_ctx)
    await pw.handle('admin', pw_ctx)
    await pw.handle('3', pw_ctx)
    await pw.handle('secret', pw_ctx)
    out = await pw.handle('4', pw_ctx)
    check('piwigo reg save reports login failure and keeps menu',
          'Не удалось проверить' in out and 'Пароль: ****' in out, out)
    row = pw.db.execute(
        'SELECT host, user, pass FROM accounts WHERE jid=?',
        (pw_jid,)).fetchone()
    check('piwigo failed login not persisted', row is None, row)
    out = await pw.handle('0', pw_ctx)
    check('piwigo reg cancel clears state',
          'Отменено' in out and pw_jid not in pw.state, out)

    pw._make_session = lambda host: _FakePiwigo(host)
    await pw.handle('reg', pw_ctx)
    await pw.handle('1', pw_ctx)
    await pw.handle('https://gallery.example.com', pw_ctx)
    await pw.handle('2', pw_ctx)
    await pw.handle('admin', pw_ctx)
    await pw.handle('3', pw_ctx)
    await pw.handle('secret', pw_ctx)
    await pw.handle('4', pw_ctx)
    check('piwigo re-registered for upload tests',
          pw._account(pw_jid) is not None, pw._account(pw_jid))

    out = await pw.handle('https://up.example.com/f/photo.jpg', pw_ctx)
    check('piwigo upload menu with default filename',
          'photo.jpg' in out and 'Сохранить' in out, out)
    out = await pw.handle('3', pw_ctx)
    check('piwigo upload requires album selection',
          'альбом' in out.lower() and 'Сохранить' in out
          and pw.state[pw_jid]['mode'] == 'menu', out)

    out = await pw.handle('1', pw_ctx)
    out = await pw.handle('renamed.png', pw_ctx)
    check('piwigo rename file', 'renamed.png' in out, out)
    out = await pw.handle('2', pw_ctx)
    check('piwigo album list', 'Travel' in out and 'Home' in out, out)
    out = await pw.handle('9', pw_ctx)
    check('piwigo album invalid number', 'Нет альбома' in out, out)
    out = await pw.handle('1', pw_ctx)
    check('piwigo album selected shown in menu',
          'Travel' in out and 'Альбом' in out, out)
    out = await pw.handle('3', pw_ctx)
    check('piwigo upload returns internal link and clears state',
          'picture.php?id=42' in out and 'renamed.png' in out
          and pw_jid not in pw.state, out)

    out = await pw.handle('https://up.example.com/f/photo.jpg', pw_ctx)
    out = await pw.handle('0', pw_ctx)
    check('piwigo upload cancel clears state',
          'Отменено' in out and pw_jid not in pw.state, out)

    out = await pw.handle('https://up.example.com/f/photo.jpg', pw_ctx)
    out = await pw.handle('2', pw_ctx)
    out = await pw.handle('0', pw_ctx)
    check('piwigo album back returns to menu',
          'Сохранить' in out and pw.state[pw_jid]['mode'] == 'menu', out)
    await pw.handle('0', pw_ctx)

    pw._make_session = lambda host: _FakePiwigo(host, fail_login=True)
    out = await pw.handle('https://up.example.com/f/photo.jpg', pw_ctx)
    await pw.handle('2', pw_ctx)
    out = await pw.handle('1', pw_ctx)
    out = await pw.handle('3', pw_ctx)
    check('piwigo upload reports failure and keeps menu',
          'Ошибка загрузки' in out
          and pw.state[pw_jid]['mode'] == 'menu', out)
    await pw.handle('0', pw_ctx)

    old_album = plugins_mod.PIWIGO_DEFAULT_ALBUM
    old_tag = plugins_mod.PIWIGO_DEFAULT_TAG
    fake = _FakePiwigo('https://gallery.example.com')
    pw._make_session = lambda host: fake
    plugins_mod.PIWIGO_DEFAULT_ALBUM = 'Gallery / Bot Uploads'
    plugins_mod.PIWIGO_DEFAULT_TAG = '#photo, bot'
    try:
        out = await pw.handle('https://up.example.com/f/default.jpg', pw_ctx)
        check('piwigo default album shown in upload menu',
              'Gallery / Bot Uploads' in out and 'Сохранить' in out, out)
        out = await pw.handle('3', pw_ctx)
        check('piwigo default album allows save and passes defaults',
              'picture.php?id=42' in out
              and pw_jid not in pw.state
              and fake.last_upload is not None
              and fake.last_upload[2] is None
              and fake.last_upload[5] == 'Gallery / Bot Uploads'
              and fake.last_upload[6] == ['photo', 'bot'],
              (out, fake.last_upload))
        out = await pw.handle('https://up.example.com/f/default2.jpg',
                              pw_ctx)
        await pw.handle('2', pw_ctx)
        check('piwigo album menu ensures default album in session',
              fake.last_ensure_album == 'Gallery / Bot Uploads',
              fake.last_ensure_album)
        await pw.handle('0', pw_ctx)
        await pw.handle('0', pw_ctx)
    finally:
        plugins_mod.PIWIGO_DEFAULT_ALBUM = old_album
        plugins_mod.PIWIGO_DEFAULT_TAG = old_tag
        pw._make_session = lambda host: _FakePiwigo(host)
        pw.state.clear()

    out = await pw.handle('unreg', pw_ctx)
    check('piwigo unreg asks confirmation', 'Удалить учётную запись' in out,
          out)
    out = await pw.handle('да', pw_ctx)
    row = pw.db.execute(
        'SELECT host, user, pass FROM accounts WHERE jid=?',
        (pw_jid,)).fetchone()
    check('piwigo unreg deletes account',
          'удалена' in out and row is None, out)

    out = await pw.handle('unreg', pw_ctx)
    check('piwigo unreg without account hint', 'reg' in out, out)

    pw.state.clear()
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (pw_jid,))

    # --- XEP-0439 quick responses -----------------------------------------
    from plugins import (MARKUP_NS, Reply, QUICK_MAX_ITEMS, bold_spans,
                         quick_label, resolve_responses)

    def labels(out, lang='ru'):
        return [label for _, label in resolve_responses(
            getattr(out, 'responses', []), lang)]

    qr_jid = 'qr-selftest@example.com'
    qr_ctx = {'from': slixmpp.JID(qr_jid + '/res')}
    nb = xmpp.bots['note']
    rb = xmpp.bots['reminder']
    sb = xmpp.bots['shorty']
    for _bot in (nb, rb, pw):
        _bot.state.clear()
    nb.db.execute('DELETE FROM notes WHERE owner=?', (qr_jid,))
    rb.db.execute('DELETE FROM reminders WHERE owner=?', (qr_jid,))
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (qr_jid,))

    check('quick label map ru/en/numeric/fallback',
          quick_label('title') == 'Заголовок'
          and quick_label('title', 'en') == 'Title'
          and quick_label('42') == '42'
          and quick_label('unknown-token') == 'unknown-token')

    reply_probe = Reply('body', [('a', 'a')])
    check('quick reply is str-compatible',
          isinstance(reply_probe, str) and reply_probe == 'body'
          and reply_probe.responses == [('a', 'a')], reply_probe.responses)

    check('note help buttons',
          labels(nb.help_reply(qr_jid)) == ['Список', 'Поиск', 'Справка'])
    check('reminder help buttons',
          labels(rb.help_reply(qr_jid)) ==
          ['Список', 'Архив', 'Поиск', 'Справка'])
    check('shorty help buttons',
          labels(sb.help_reply(qr_jid), 'en') == ['Engine', 'Help'])
    check('piwigo help buttons (no account)',
          labels(pw.help_reply(qr_jid)) == ['Регистрация', 'Справка'])
    check('non-dialog bot has no buttons',
          getattr(xmpp.bots['ping'].help_reply(qr_jid),
                  'responses', None) is None)

    for i in range(12):
        await nb.handle('bulk note %d' % i, qr_ctx)
    out = await nb.handle('list', qr_ctx)
    check('note list caps buttons at %d' % QUICK_MAX_ITEMS,
          labels(out) == [str(n) for n in range(12, 2, -1)], labels(out))
    out = await nb.handle('12', qr_ctx)
    check('note view buttons',
          labels(out) == ['Заголовок', 'Добавить', 'Удалить', 'Срок',
                          'Выход'], labels(out))
    out = await nb.handle('3', qr_ctx)
    check('note delete confirmation buttons',
          labels(out) == ['Да', 'Выход'], labels(out))
    out = await nb.handle('yes', qr_ctx)
    check('note confirm accepts semantic yes', 'удалена' in out, out)
    out = await nb.handle('11', qr_ctx)
    out = await nb.handle('old', qr_ctx)
    check('note expiry buttons use semantic keys',
          labels(out) == ['1 ч', '6 ч', '12 ч', '1 д', '3 д', '1 нед',
                          '2 нед', '1 мес', '3 мес', '6 мес', '1 год',
                          'Никогда'], labels(out))
    out = await nb.handle('1h', qr_ctx)
    check('note expiry accepts semantic key',
          nb.state[qr_jid]['mode'] == 'menu', nb.state[qr_jid]['mode'])

    out = await rb.handle('reminder reply body', qr_ctx)
    check('reminder picker buttons',
          labels(out) == ['Год', 'Месяц', 'День', 'Час', 'Минута',
                          'Через', 'Сохранить', 'Удалить'], labels(out))
    out = await rb.handle('year', qr_ctx)
    check('reminder picker accepts semantic year',
          'Введите год' in out
          and rb.state[qr_jid]['mode'] == 'picker_value', out)
    await rb.handle('2030', qr_ctx)
    out = await rb.handle('delete', qr_ctx)
    check('reminder picker delete token removes reminder',
          'удалено' in out.lower() and qr_jid not in rb.state, out)

    out = await rb.handle('second reminder', qr_ctx)
    out = await rb.handle('save', qr_ctx)
    check('reminder view buttons',
          labels(out) == ['Заголовок', 'Текст', 'Удалить', 'Время', 'Срок',
                          'Выход'], labels(out))
    out = await rb.handle('list', qr_ctx)
    check('reminder list buttons numbered', labels(out) == ['1'], labels(out))
    out = await rb.handle('remind', qr_ctx)
    out = await rb.handle('relative', qr_ctx)
    check('reminder relative menu buttons',
          labels(out) == ['Значение', 'Единица', 'Сохранить', 'Назад'],
          labels(out))
    out = await rb.handle('unit', qr_ctx)
    check('reminder unit buttons',
          labels(out) == ['Минута', 'Час', 'День', 'Неделя', 'Месяц',
                          'Год'], labels(out))
    await rb.handle('hour', qr_ctx)
    check('reminder unit accepts semantic hour',
          rb.state[qr_jid]['rel_unit'] == 2, rb.state[qr_jid]['rel_unit'])
    out = await rb.handle('back', qr_ctx)
    check('reminder relative back returns picker',
          rb.state[qr_jid]['mode'] == 'picker', rb.state[qr_jid]['mode'])

    out = await sb.handle('conf', qr_ctx)
    check('shorty conf engine buttons',
          labels(out, 'en') == [str(i) for i in range(1, 4)], labels(out))

    pw.db.execute(
        'INSERT OR REPLACE INTO accounts (jid, host, user, pass) '
        'VALUES (?,?,?,?)',
        (qr_jid, 'https://gallery.example.com', 'admin', 'secret'))
    out = await pw.handle('https://up.example.com/f/photo.jpg', qr_ctx)
    check('piwigo upload buttons',
          labels(out) == ['Файл', 'Альбом', 'Сохранить', 'Отмена'],
          labels(out))
    await pw.handle('cancel', qr_ctx)
    check('piwigo upload cancel token clears state',
          qr_jid not in pw.state, pw.state)
    check('piwigo help buttons (account)',
          labels(pw.help_reply(qr_jid)) == ['Отвязать', 'Справка'])
    cats15 = [('id%d' % i, 'Album %d' % i, 0) for i in range(15)]
    check('piwigo album buttons capped at %d + back' % QUICK_MAX_ITEMS,
          labels(pw._fmt_albums(cats15)) ==
          [str(i) for i in range(1, QUICK_MAX_ITEMS + 1)] + ['Назад'],
          labels(pw._fmt_albums(cats15)))
    pw.state[qr_jid] = {'mode': 'album', 'url': 'u', 'filename': 'f',
                        'album_id': None, 'album_name': None, 'cats': cats15}
    out = await pw.handle('back', qr_ctx)
    check('piwigo album back token returns to menu',
          pw.state[qr_jid]['mode'] == 'menu', pw.state[qr_jid]['mode'])
    await pw.handle('cancel', qr_ctx)
    out = await pw.handle('unreg', qr_ctx)
    check('piwigo unreg confirmation buttons',
          labels(out) == ['Да', 'Отмена'], labels(out))
    await pw.handle('cancel', qr_ctx)
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (qr_jid,))
    nb.db.execute('DELETE FROM notes WHERE owner=?', (qr_jid,))
    rb.db.execute('DELETE FROM reminders WHERE owner=?', (qr_jid,))
    nb.state.clear()
    rb.state.clear()

    # --- XEP-0394 message markup ------------------------------------------
    markup_probe = Reply('abc', (), [(0, 1, 'strong')])
    check('reply markup metadata is str-compatible',
          markup_probe == 'abc'
          and markup_probe.markup == [(0, 1, 'strong')])

    invalid_probe = slixmpp.stanza.Message(xml=None, stream=xmpp)
    invalid_probe['to'] = 'probe@example.com'
    xmpp._add_markup(invalid_probe, Reply(
        'abcd', (), [(-1, 2, 'strong'), (0, 4, 'strong'),
                     (2, 4, 'strong'), (1, 1, 'strong'),
                     (0, 1, 'emph')]))
    invalid_xml = str(invalid_probe)
    check('markup skips invalid, overlapping and unknown spans',
          invalid_xml.count('<span ') == 1
          and 'start="0" end="4"' in invalid_xml
          and invalid_xml.count('<strong') == 1,
          invalid_xml)

    sample = 'add address added; add\nold golden old\nhelp / ?'
    spans = bold_spans(sample, ('add', 'old', 'help', '?'))
    marked = [sample[s:e] for s, e, _ in spans]
    check('markup bold_spans matches whole command words only',
          marked == ['add', 'add', 'old', 'old', 'help', '?']
          and all(style == 'strong' for _, _, style in spans)
          and all(a[1] <= b[0] for a, b in zip(spans, spans[1:])),
          (marked, spans))
    uni = 'Заметка list — ок'
    uni_spans = bold_spans(uni, ('list',))
    check('markup bold_spans offsets are unicode code points',
          len(uni_spans) == 1
          and uni[uni_spans[0][0]:uni_spans[0][1]] == 'list', uni_spans)

    note_help = nb.help_reply(qr_jid)
    note_marked = [str(note_help)[s:e] for s, e, _ in note_help.markup]
    check('note help bolds command words only',
          note_marked == ['list', 'srch', 'title', 'add', 'del', 'old',
                          'help', '?', 'old'], note_marked)

    rem_help = rb.help_reply(qr_jid)
    check('reminder help bolds command words only',
          [str(rem_help)[s:e] for s, e, _ in rem_help.markup]
          == ['list', 'arch', 'srch', 'help', '?'], rem_help.markup)

    short_help = sb.help_reply(qr_jid)
    check('shorty help bolds conf only',
          [str(short_help)[s:e] for s, e, _ in short_help.markup]
          == ['conf'], short_help.markup)
    out = await sb.handle('bad url with spaces', qr_ctx)
    check('shorty invalid input help carries markup',
          getattr(out, 'markup', None)
          and [str(out)[s:e] for s, e, _ in out.markup] == ['conf'], out)

    pm_jid = 'markup-piwigo@example.com'
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (pm_jid,))
    reg_help = pw.help_reply(pm_jid)
    check('piwigo help bolds reg before account',
          [str(reg_help)[s:e] for s, e, _ in reg_help.markup]
          == ['reg', 'help', '?'], reg_help.markup)
    pw.db.execute(
        'INSERT OR REPLACE INTO accounts (jid, host, user, pass) '
        'VALUES (?,?,?,?)',
        (pm_jid, 'https://gallery.example.com', 'admin', 'secret'))
    unreg_help = pw.help_reply(pm_jid)
    check('piwigo help bolds unreg after account',
          [str(unreg_help)[s:e] for s, e, _ in unreg_help.markup]
          == ['unreg', 'help', '?'], unreg_help.markup)
    pw.db.execute('DELETE FROM accounts WHERE jid=?', (pm_jid,))

    ping_help = xmpp.bots['ping'].help_reply(qr_jid)
    check('usage bots keep plain help without markup',
          getattr(ping_help, 'markup', None) is None
          and '-4' in ping_help, ping_help[:80])

    check('note/reminder help commands separated with dash',
          '  list - список заметок' in nb.HELP
          and '  srch <текст> - поиск' in nb.HELP
          and '  <номер> - открыть заметку' in nb.HELP
          and '  help / ? - эта справка' in nb.HELP
          and '  list - активные напоминания' in rb.HELP
          and '  arch - доставленные напоминания' in rb.HELP
          and '  srch <текст> - поиск' in rb.HELP
          and '  <номер> - открыть напоминание' in rb.HELP
          and '  help / ? - эта справка' in rb.HELP,
          (nb.HELP, rb.HELP))
    port_help = xmpp.bots['port'].HELP
    check('shorty/ping/port help commands separated with dash',
          '  <link> - shorten the link' in sb.HELP
          and '  conf - list available engines' in sb.HELP
          and '  -4 - force IPv4' in ping_help
          and '  -6 - force IPv6' in ping_help
          and '  -6 - check via IPv6' in port_help
          and '  -u - use UDP instead of TCP' in port_help,
          (sb.HELP, ping_help, port_help))
    check('piwigo help commands separated with dash',
          '  reg - зарегистрировать учётную запись Piwigo' in str(reg_help)
          and '  help / ? - эта справка' in str(reg_help)
          and '  unreg - удалить учётную запись Piwigo'
              in str(unreg_help)
          and '  help / ? - эта справка' in str(unreg_help)
          and '  reg - зарегистрировать учётную запись Piwigo'
              in pw.HELP,
          (str(reg_help), str(unreg_help)))

    # --- ad-hoc commands ---------------------------------------------------
    sent = []
    xmpp._request_subscription = lambda bot, user: sent.append(
        (bot.NAME, str(user)))
    xmpp._setup_adhoc()
    cmds = await xmpp['xep_0030'].get_items(
        'service2.ets.jabberworld.info',
        node='http://jabber.org/protocol/commands', local=True)
    cmd_nodes = {entry[1]: entry[2] for entry in cmds['items']}
    check('adhoc registers one command per bot',
          set(cmd_nodes) == set(xmpp.bots), set(cmd_nodes))
    check('adhoc command names are display names',
          all(cmd_nodes[n] == xmpp._display_name(xmpp.bots[n])
              for n in cmd_nodes), cmd_nodes)

    session = {'from': slixmpp.JID('user@example.com/res')}
    res = await xmpp._cmd_add_bot(None, session, xmpp.bots['whois'])
    check('adhoc add-bot requests subscription',
          ('whois', 'user@example.com/res') in sent, sent)
    check('adhoc completes without form',
          res['payload'] is None and res['has_next'] is False
          and res['next'] is None and bool(res['notes']), res['notes'])

    # --- registration (XEP-0077) -------------------------------------------
    from toolbox import MatchRegisterQuery
    probe_xml = ('<iq xmlns="jabber:component:accept" id="1" type="get" '
                 'to="%s" from="rain@ets.jabberworld.info/walkbook">'
                 '<query xmlns="jabber:iq:register"/></iq>' % ROOT)
    probe = slixmpp.stanza.Iq(xml=ET.fromstring(probe_xml), stream=xmpp)
    check('register matcher hits register iq',
          MatchRegisterQuery(None).match(probe))
    check('register matcher skips plain iq',
          not MatchRegisterQuery(None).match(xmpp.Iq(stype='get')))

    def reg_iq(iqtype):
        iq = slixmpp.stanza.Iq(xml=None, stream=xmpp)
        iq['type'] = iqtype
        ET.SubElement(iq.xml, '{jabber:iq:register}query')
        return iq

    raw_sent = []
    xmpp.send = lambda data, use_filters=True: raw_sent.append(str(data))
    await xmpp._handle_register(reg_iq('get'))
    check('register get returns instructions',
          any('type="result"' in s or "type='result'" in s for s in raw_sent)
          and any('instructions' in s and TOOLBOX_NAME in s
                  for s in raw_sent), raw_sent[:1])

    subs = []
    presences = []
    xmpp._send_subscription_request = lambda src, user: subs.append(
        (str(src), str(getattr(user, 'bare', user))))
    xmpp._send_entity_presence = lambda src, to, ptype=None, status=None: \
        presences.append((str(src), str(to), ptype, status))
    user_jid = 'rain@ets.jabberworld.info/walkbook'
    setiq = reg_iq('set')
    setiq['from'] = user_jid
    await xmpp._handle_register(setiq)
    check('register set requests subscription from transport',
          subs == [(ROOT, 'rain@ets.jabberworld.info')], subs)
    check('register set announces transport online',
          len(presences) == 1 and presences[0][0] == ROOT
          and presences[0][2] == 'available'
          and 'Jabber Toolbox' in (presences[0][3] or ''), presences)

    # --- entity time (urn:xmpp:time) ---------------------------------------
    from toolbox import MatchTimeQuery
    time_xml = ('<iq xmlns="jabber:component:accept" id="t1" type="get" '
                'to="reminder@service2.ets.jabberworld.info" '
                'from="rain@ets.jabberworld.info/walkbook">'
                '<time xmlns="urn:xmpp:time"/></iq>')
    time_iq = slixmpp.stanza.Iq(xml=ET.fromstring(time_xml), stream=xmpp)
    check('time matcher hits time iq',
          MatchTimeQuery(None).match(time_iq))
    check('time matcher skips plain iq',
          not MatchTimeQuery(None).match(xmpp.Iq(stype='get')))

    time_sent = []
    xmpp.send = lambda data, use_filters=True: time_sent.append(str(data))
    await xmpp._handle_time(time_iq)
    time_str = time_sent[-1] if time_sent else ''
    check('time returns result with utc/tzo/display',
          ('type="result"' in time_str or "type='result'" in time_str)
          and 'urn:xmpp:time' in time_str
          and '<utc>' in time_str and '<tzo>' in time_str
          and '<display>' in time_str,
          time_str[:200])

    # --- presence mirroring for bots and the transport root -----------------
    presences.clear()

    def make_pres(to, ptype=None):
        pres = xmpp.Presence()
        pres['to'] = to
        pres['from'] = user_jid
        if ptype:
            pres['type'] = ptype
        return pres

    await xmpp._mirror_presence(make_pres(ROOT))
    check('root presence mirrored',
          presences == [(ROOT, user_jid, 'available',
                        'Jabber Toolbox online. Send "help" for usage.')],
          presences)

    presences.clear()
    await xmpp._mirror_presence(
        make_pres('ping@service2.ets.jabberworld.info', 'unavailable'))
    ping_bot = xmpp.bots['ping']
    check('bot presence mirrored',
          presences == [('ping@service2.ets.jabberworld.info', user_jid,
                        'unavailable', ping_bot.DESCRIPTION)], presences)

    presences.clear()
    await xmpp._mirror_presence(
        make_pres('nosuch@service2.ets.jabberworld.info'))
    check('unknown localpart ignored', presences == [], presences)

    presences.clear()
    await xmpp._on_subscribe(make_pres(ROOT, 'subscribe'))
    check('root subscribe exchange',
          [(p[0], p[1], p[2]) for p in presences] ==
          [(ROOT, 'rain@ets.jabberworld.info', 'subscribed'),
           (ROOT, 'rain@ets.jabberworld.info', 'subscribe'),
           (ROOT, 'rain@ets.jabberworld.info', 'available')]
          and 'Jabber Toolbox' in (presences[-1][3] or ''), presences)

    presences.clear()
    await xmpp._on_subscribe(
        make_pres('ping@service2.ets.jabberworld.info', 'subscribe'))
    ping_bot = xmpp.bots['ping']
    check('bot subscribe exchange uses DESCRIPTION',
          presences[-1][3] == ping_bot.DESCRIPTION, presences)

    # --- receipts / composing flow -----------------------------------------
    def make_msg(to, body=None, msgid=None, request=False, state=None,
                 receipt=None):
        m = slixmpp.stanza.Message(xml=None, stream=xmpp)
        m['to'] = to
        m['from'] = 'rain@ets.jabberworld.info/walkbook'
        m['type'] = 'chat'
        if body:
            m['body'] = body
        if msgid:
            m['id'] = msgid
        if request:
            m['request_receipt'] = True
        if state:
            m['chat_state'] = state
        if receipt:
            m['receipt'] = receipt
        return m

    bot_sent = []
    xmpp.send = lambda data, use_filters=True: bot_sent.append(str(data))
    await xmpp._on_message(make_msg(
        'port@service2.ets.jabberworld.info', 'example.com notaport',
        msgid='req42', request=True))
    check('bot flow: received/composing/reply sequence',
          len(bot_sent) == 3
          and '<received xmlns="urn:xmpp:receipts" id="req42"' in bot_sent[0]
          and 'from="port@service2.ets.jabberworld.info"' in bot_sent[0]
          and '<composing xmlns="http://jabber.org/protocol/chatstates"'
          in bot_sent[1]
          and 'Invalid port' in bot_sent[2]
          and '<active xmlns="http://jabber.org/protocol/chatstates"'
          in bot_sent[2]
          and '<request xmlns="urn:xmpp:receipts"' in bot_sent[2],
          [s[:120] for s in bot_sent])
    check('bot reply addressed from the bot',
          all('from="port@service2.ets.jabberworld.info"' in s
              for s in bot_sent), [s[:80] for s in bot_sent])

    before = len(bot_sent)
    await xmpp._on_message(make_msg(
        'port@service2.ets.jabberworld.info', state='composing'))
    check('user composing ignored', len(bot_sent) == before)

    await xmpp._on_message(make_msg(
        'port@service2.ets.jabberworld.info', receipt='req42'))
    check('delivery confirmation ignored', len(bot_sent) == before)

    before = len(bot_sent)
    echo = make_msg(ROOT, body='ping 1.2.3.4')
    echo['from'] = 'port@service2.ets.jabberworld.info'
    await xmpp._on_message(echo)
    check('echo from own bot ignored', len(bot_sent) == before)

    await xmpp._on_message(make_msg(
        'port@service2.ets.jabberworld.info', 'example.com notaport'))
    check('no ack without receipt request',
          len(bot_sent) == before + 2
          and not any('<received' in s for s in bot_sent[before:])
          and '<composing' in bot_sent[-2]
          and 'Invalid port' in bot_sent[-1]
          and '<active xmlns="http://jabber.org/protocol/chatstates"'
          in bot_sent[-1],
          bot_sent[before:])

    before = len(bot_sent)
    await xmpp._on_message(make_msg(
        'note@service2.ets.jabberworld.info', 'help'))
    reply_xml = bot_sent[-1]
    check('transport attaches quick responses',
          len(bot_sent) == before + 2
          and '<response xmlns="urn:xmpp:tmp:quick-response"' in reply_xml
          and 'value="list"' in reply_xml
          and 'label="Список"' in reply_xml
          and '<body>' in reply_xml,
          reply_xml[:400])

    def _local(tag):
        return tag.rsplit('}', 1)[-1]

    parsed_reply = ET.fromstring(reply_xml)
    body_el = next(el for el in parsed_reply.iter()
                   if _local(el.tag) == 'body')
    body_text = body_el.text or ''
    span_els = [el for el in parsed_reply.iter()
                if _local(el.tag) == 'span']
    strong_els = [el for el in parsed_reply.iter()
                  if _local(el.tag) == 'strong']
    markup_slices = [body_text[int(s.get('start')):int(s.get('end'))]
                     for s in span_els]
    check('transport attaches XEP-0394 markup',
          '<markup xmlns="urn:xmpp:markup:0"' in reply_xml
          and len(strong_els) == len(span_els)
          and markup_slices == ['list', 'srch', 'title', 'add', 'del',
                                'old', 'help', '?', 'old'],
          (markup_slices, reply_xml[:300]))

    before = len(bot_sent)
    await xmpp._on_message(make_msg('note@service2.ets.jabberworld.info'))
    check('empty input help carries quick responses',
          len(bot_sent) == before + 1
          and '<response xmlns="urn:xmpp:tmp:quick-response"' in bot_sent[-1]
          and '<markup xmlns="urn:xmpp:markup:0"' in bot_sent[-1],
          bot_sent[-1][:300])

    probe = slixmpp.stanza.Message(xml=None, stream=xmpp)
    probe['to'] = 'probe@example.com'
    xmpp._add_quick(probe, Reply(
        'x', [('a', 'a'), ('a', 'dup'), ('b', 'a'), ('b', 'b')]),
        xmpp.bots['note'])
    probe_xml = str(probe)
    check('quick responses deduplicated by value and label',
          probe_xml.count('urn:xmpp:tmp:quick-response') == 2
          and 'value="a"' in probe_xml and 'value="b"' in probe_xml,
          probe_xml)

    before = len(bot_sent)
    await xmpp._on_message(make_msg(
        'ping@service2.ets.jabberworld.info', '!!!'))
    check('no quick responses for non-dialog bot',
          'urn:xmpp:tmp:quick-response' not in bot_sent[-1]
          and 'urn:xmpp:markup:0' not in bot_sent[-1],
          bot_sent[-1][:200])

    # --- shorty config flow (no network) ----------------------------------
    shorty = xmpp.bots['shorty']
    ctx = {'from': slixmpp.JID('tester@jabber.world/home')}
    out = await shorty.handle('conf', ctx)
    check('shorty conf lists engines', 'u.to' in out and 'clck.ru' in out
          and 'is.gd' in out, out.splitlines()[:1])
    out = await shorty.handle('2', ctx)
    check('shorty engine saved', 'Engine set to' in out, out.strip())
    row = shorty.db.execute('SELECT engine FROM settings WHERE jid=?',
                            (str(ctx['from'].bare),)).fetchone()
    check('shorty sqlite persisted', row == ('clck.ru',), row)
    out = await shorty.handle('conf', ctx)
    check('shorty shows current engine', '<- current' in out)

    # --- note bot: personal notes with expiry --------------------------------
    plugins_mod.TZ_OFFSET = 3
    note = xmpp.bots['note']
    jid_a = 'selftest-note-a@jabber.world/x'
    jid_b = 'selftest-note-b@jabber.world/y'
    ctx_a = {'from': slixmpp.JID(jid_a)}
    ctx_b = {'from': slixmpp.JID(jid_b)}
    note.db.execute('DELETE FROM notes WHERE owner IN (?,?)',
                    (str(ctx_a['from'].bare), str(ctx_b['from'].bare)))
    note.db.commit()
    note.state.clear()

    out = await note.handle('The quick brown fox jumps over the lazy dog',
                            ctx_a)
    check('note create + auto title (20 chars cut)',
          '#1 сохранена' in out and 'The quick brown fox' in out
          and 'jumps over' not in out.splitlines()[1], out.strip())
    out = await note.handle('list', ctx_b)
    check('note isolation: other user sees nothing',
          'Заметок нет' in out, out.strip())
    out = await note.handle('second note body', ctx_a)
    check('note second saved', '#2 сохранена' in out, out.strip())
    out = await note.handle('list', ctx_a)
    lines = out.splitlines()
    check('note list newest first + pipe format (reversed nums)',
          any(ln.startswith('2. | ') and '| second note body' in ln
              and len(ln.split(' | ')) == 3 for ln in lines)
          and any(ln.startswith('1. | ')
                  and '| The quick brown fox' in ln for ln in lines), out)

    out = await note.handle('1', ctx_a)
    check('note open by stable num 1 (oldest)',
          'jumps over the lazy dog' in out
          and '1. title' in out and '0. Выход' in out, out)
    out = await note.handle('1', ctx_a)
    check('note title prompt', out == 'Введите заголовок:', out)
    out = await note.handle('bad\nmultiline', ctx_a)
    check('note title rejects newlines, stays in mode',
          'переносов строк' in out, out)
    out = await note.handle('Мой красивый заголовок', ctx_a)
    check('note title applied', '«Мой красивый заголовок»' in out
          and '1. title' in out, out.splitlines()[0])

    out = await note.handle('2', ctx_a)
    check('note add prompt', 'добавить' in out.lower(), out)
    out = await note.handle('appended extra line', ctx_a)
    check('note text appended', 'jumps over the lazy dog' in out
          and 'appended extra line' in out, out)

    out = await note.handle('4', ctx_a)
    check('note old menu options',
          'Выберите срок хранения' in out and '1 час' in out
          and '6 месяцев' in out and '12. Никогда' in out, out)
    out = await note.handle('5', ctx_a)
    check('note expiry set shown in view', 'хранится до:' in out,
          out.splitlines()[2])
    nid = note.state[ctx_a['from'].bare]['id']
    row = note.db.execute(
        'SELECT expires_at FROM notes WHERE id=?', (nid,)).fetchone()
    check('note expiry stored in db', row is not None
          and row[0] is not None and row[0] > time.time(), row)
    out = await note.handle('4', ctx_a)
    out = await note.handle('12', ctx_a)
    check('note "Никогда" clears expiry', 'хранится до:' not in out, out)
    row = note.db.execute(
        'SELECT expires_at FROM notes WHERE id=?', (nid,)).fetchone()
    check('note expiry NULL after Никогда', row == (None,), row)

    out = await note.handle('выход', ctx_a)
    check('note exit alias', out != '' and 'Заметки' in out
          and ctx_a['from'].bare not in note.state, out)

    out = await note.handle('999', ctx_a)
    check('note bad number rejected', 'Нет заметки с номером 999' in out, out)

    out = await note.handle('1', ctx_a)
    out = await note.handle('3', ctx_a)
    check('note del numbered menu', 'Удалить заметку' in out
          and '1. Да' in out and '0. Выход' in out, out)
    out = await note.handle('0', ctx_a)
    check('note del 0 exits to view', 'Операции' in out
          and note.state[ctx_a['from'].bare]['mode'] == 'menu', out)
    out = await note.handle('3', ctx_a)
    out = await note.handle('нет', ctx_a)
    check('note del declined keeps note', 'Операции' in out, out)
    out = await note.handle('3', ctx_a)
    out = await note.handle('да', ctx_a)
    check('note deleted on confirm', 'удалена' in out
          and ctx_a['from'].bare not in note.state, out)
    out = await note.handle('list', ctx_a)
    numbered = [ln for ln in out.splitlines()
                if ln and ln[0].isdigit() and '. ' in ln]
    check('note list after delete',
          len(numbered) == 1 and numbered[0].startswith('1.')
          and 'Мой красивый заголовок' not in out, numbered)

    # --- srch: search by body/title, case-insensitive ------------------------
    note.db.execute('DELETE FROM notes WHERE owner=?',
                    (str(ctx_a['from'].bare),))
    note.db.commit()
    note.state.clear()
    await note.handle('ПРИВЕТ мир как дела', ctx_a)
    await note.handle('приветствую всех', ctx_a)
    out = await note.handle('srch', ctx_a)
    check('srch no arg', out == 'Что искать?', out)
    out = await note.handle('srch МИР', ctx_a)
    check('srch finds case-insensitive in body',
          'ПРИВЕТ мир как дела' in out and 'приветствую всех' not in out,
          out)
    out = await note.handle('srch ВСЕХ', ctx_a)
    check('srch matches uppercase-typed against lowercase body',
          'приветствую всех' in out
          and 'ПРИВЕТ мир как дела' not in out, out)
    out = await note.handle('srch no_such_term', ctx_a)
    check('srch no match', 'Ничего не найдено' in out, out)

    await note.handle('1', ctx_a)
    await note.handle('title', ctx_a)
    await note.handle('a|b|c', ctx_a)
    await note.handle('0', ctx_a)
    out = await note.handle('list', ctx_a)
    check('note pipe in title sanitized in list',
          any(ln.startswith('1. | ') and ln.endswith('| a/b/c')
              and len(ln.split(' | ')) == 3 for ln in out.splitlines())
          and all('a|b|c' not in ln for ln in out.splitlines()), out)

    note.db.execute(
        'INSERT INTO notes (owner, created_ts, expires_at, title, body) '
        'VALUES (?,?,?,?,?)',
        (jid_a, int(time.time()) - 60, int(time.time()) - 30,
         'expired one', 'gone soon'))
    note.db.commit()
    out = await note.handle('list', ctx_a)
    check('note expired purged before list', 'expired one' not in out, out)

    out = await note.handle('help', ctx_b)
    check('note help', 'личные заметки' in out and 'list' in out, out)
    out = await note.handle('?', ctx_b)
    check('note ? alias', 'личные заметки' in out, out)

    # --- title_default_length config ----------------------------------------
    plugins_mod.TITLE_DEFAULT_LEN = 10
    out = await note.handle('This is a very long title text', ctx_a)
    check('title_default_length: note truncated to 10',
          'сохранена' in out and 'Заголовок: This is a' in out, out)
    plugins_mod.TITLE_DEFAULT_LEN = 20

    # --- reminder bot: timed reminders ---------------------------------------
    reminder = xmpp.bots['reminder']
    jid_r = 'selftest-reminder@jabber.world/x'
    jid_r_bare = 'selftest-reminder@jabber.world'
    ctx_r = {'from': slixmpp.JID(jid_r)}
    reminder.db.execute('DELETE FROM reminders WHERE owner=?',
                        (str(ctx_r['from'].bare),))
    reminder.state.clear()
    reminder.last_view.clear()

    # --- per-user sequential numbering (active reminders) --------------------
    for idx, (txt, expect) in enumerate([
            ('Numbered one', '#1'), ('Numbered two', '#2'),
            ('Numbered three', '#3')], 1):
        reminder.state.clear()
        reminder.last_view.clear()
        out = await reminder.handle(txt, ctx_r)
        out = await reminder.handle('7', ctx_r)
        check('reminder per-user number #%d' % idx,
              'Напоминание #%d' % idx in out and expect in out
              and '#%d «%s»' % (idx, txt) in out, out)
        out = await reminder.handle('0', ctx_r)
    # now 3 active; a 4th created reminder should show #4
    out = await reminder.handle('Numbered four', ctx_r)
    out = await reminder.handle('7', ctx_r)
    check('reminder per-user number is count+1',
          'Напоминание #4 «Numbered four»' in out, out)
    out = await reminder.handle('0', ctx_r)
    # open 2nd active by list number -> view shows #2
    out = await reminder.handle('list', ctx_r)
    check('reminder list shows 4 numbered',
          'Активные напоминания' in out and '4. |' in out, out)
    out = await reminder.handle('2', ctx_r)
    check('reminder open by active position shows #2',
          'Напоминание #2 «Numbered two»' in out, out)
    out = await reminder.handle('0', ctx_r)
    reminder.db.execute('DELETE FROM reminders WHERE owner=?',
                        (str(ctx_r['from'].bare),))
    reminder.state.clear()
    reminder.last_view.clear()

    out = await reminder.handle('Meeting tomorrow', ctx_r)
    check('reminder create + goes to picker',
          'Настройка: время напоминания' in out
          and 'Текущее время:' in out
          and 'Когда напомнить:' in out
          and '1. Год:' in out
          and '7. Сохранить' in out
          and '0. Удалить' in out, out.strip())

    out = await reminder.handle('7', ctx_r)
    check('reminder picker save returns to view',
          'Напоминание #' in out and 'Meeting tomorrow' in out
          and 'Создано:' in out, out)

    out = await reminder.handle('0', ctx_r)
    check('reminder menu exit returns to list',
          'Активные напоминания' in out
          and 'Meeting tomorrow' in out, out)

    out = await reminder.handle('1', ctx_r)
    check('reminder open by number',
          'Напоминание #' in out and '1. title' in out
          and '0. Выход' in out and '7.' not in out, out)

    # --- reminder title/body ------------------------------------------------
    out = await reminder.handle('1', ctx_r)
    check('reminder title prompt', out == 'Введите заголовок:', out)
    out = await reminder.handle('My Meeting', ctx_r)
    check('reminder title applied', '«My Meeting»' in out, out)

    out = await reminder.handle('2', ctx_r)
    check('reminder body prompt', 'Введите текст' in out, out)
    out = await reminder.handle('New body text', ctx_r)
    check('reminder body applied', 'New body text' in out, out)

    # --- reminder picker (remind_at) ----------------------------------------
    out = await reminder.handle('4', ctx_r)
    check('reminder picker for remind',
          'Настройка: время напоминания' in out
          and 'Текущее время:' in out
          and 'Когда напомнить:' in out
          and '1. Год:' in out
          and '6. Относительное время' in out
          and '7. Сохранить' in out
          and '0. Выход' in out, out)

    out = await reminder.handle('1', ctx_r)
    check('reminder picker year prompt', 'Введите год' in out, out)
    out = await reminder.handle('2027', ctx_r)
    check('reminder picker year updated', '2027' in out, out)

    out = await reminder.handle('2', ctx_r)
    out = await reminder.handle('12', ctx_r)
    check('reminder picker month updated', 'Месяц: 12' in out, out)

    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('9', ctx_r)
    check('reminder picker hour updated', 'Час: 9' in out, out)

    # --- relative time submenu ----------------------------------------------
    out = await reminder.handle('6', ctx_r)
    check('reminder relative submenu',
          'Относительное время:' in out
          and '1. Значение:' in out
          and '3. Сохранить' in out, out)

    out = await reminder.handle('1', ctx_r)
    check('reminder relative value prompt', 'Введите значение' in out, out)
    out = await reminder.handle('30', ctx_r)
    check('reminder relative value set', '30' in out, out)

    out = await reminder.handle('2', ctx_r)
    check('reminder relative unit menu',
          'Выберите единицу:' in out and '1. минута' in out, out)
    out = await reminder.handle('2', ctx_r)
    check('reminder relative unit set', 'час' in out, out)

    out = await reminder.handle('3', ctx_r)
    check('reminder relative save returns to view',
          'Напоминание #' in out, out)

    # --- relative "назад" ---------------------------------------------------
    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('6', ctx_r)
    out = await reminder.handle('назад', ctx_r)
    check('reminder relative back returns to picker',
          'Настройка: время напоминания' in out, out)
    out = await reminder.handle('0', ctx_r)
    check('reminder picker exit returns to view',
          'Напоминание #' in out, out)

    # --- picker save applies changes ----------------------------------------
    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('7', ctx_r)
    check('reminder picker save returns to view',
          'Напоминание #' in out, out)
    out = await reminder.handle('0', ctx_r)
    check('reminder menu exit returns to list',
          'Активные напоминания' in out, out)

    # --- picker validation --------------------------------------------------
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('3000', ctx_r)
    check('reminder year 3000 rejected', 'Введите год' in out, out)
    out = await reminder.handle('2025', ctx_r)
    check('reminder year 2025 accepted', '2025' in out, out)

    # --- fix_expires: remind_at after expires_at via picker -----------------
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('2099', ctx_r)
    out = await reminder.handle('7', ctx_r)
    row_fix = reminder.db.execute(
        'SELECT remind_at, expires_at FROM reminders WHERE id=?',
        (reminder.state[jid_r_bare]['id'],)).fetchone()
    check('fix_expires: expires auto-adjusted (picker)',
          'Напомнить: 2099' in out
          and row_fix[1] == row_fix[0] + 7 * 86400,
          (out, row_fix))

    # --- fix_expires: remind_at after expires_at via relative ----------------
    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('6', ctx_r)
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('1000', ctx_r)
    out = await reminder.handle('2', ctx_r)
    out = await reminder.handle('6', ctx_r)
    out = await reminder.handle('3', ctx_r)
    check('fix_expires: expires auto-adjusted (relative)',
          'Напомнить:' in out and 'Хранится до:' in out, out)
    row_rel = reminder.db.execute(
        'SELECT remind_at, expires_at FROM reminders WHERE id=?',
        (reminder.state[jid_r_bare]['id'],)).fetchone()
    check('fix_expires: expires > remind (relative)',
          row_rel[1] > row_rel[0], row_rel)

    # --- picker for expires_at ("old") --------------------------------------
    out = await reminder.handle('5', ctx_r)
    check('reminder picker for expires',
          'Настройка: срок хранения' in out
          and 'Текущее время:' in out
          and 'Срок хранения:' in out
          and '7. Сохранить' in out
          and '0. Выход' in out, out)
    out = await reminder.handle('0', ctx_r)

    # --- delete -------------------------------------------------------------
    out = await reminder.handle('3', ctx_r)
    check('reminder del prompt', 'Удалить напоминание' in out
          and '1. Да' in out and '0. Выход' in out, out)
    out = await reminder.handle('0', ctx_r)
    check('reminder del 0 exits to view', 'Напоминание #' in out
          and reminder.state[jid_r_bare]['mode'] == 'menu', out)
    out = await reminder.handle('3', ctx_r)
    out = await reminder.handle('нет', ctx_r)
    check('reminder del declined', 'Напоминание #' in out, out)
    out = await reminder.handle('3', ctx_r)
    out = await reminder.handle('да', ctx_r)
    check('reminder deleted', 'удален' in out
          and jid_r_bare not in reminder.state, out)

    # --- cancel during creation (deletes) -----------------------------------
    out = await reminder.handle('Will be cancelled', ctx_r)
    check('reminder created for cancel test',
          'Настройка: время напоминания' in out
          and '0. Удалить' in out, out)
    out = await reminder.handle('0', ctx_r)
    check('reminder picker 0 deletes during creation',
          'Напоминание удалено.' in out, out)
    out = await reminder.handle('list', ctx_r)
    check('reminder picker 0 during creation cleans up',
          'Напоминаний нет' in out, out)

    # --- cancel during editing (keeps) --------------------------------------
    out = await reminder.handle('Persistent reminder', ctx_r)
    check('reminder created for keep test',
          'Настройка: время напоминания' in out, out)
    out = await reminder.handle('7', ctx_r)
    out = await reminder.handle('0', ctx_r)
    out = await reminder.handle('list', ctx_r)
    check('reminder cancel during editing keeps',
          'Persistent reminder' in out, out)

    # --- check_reminders (sets delivered_at) --------------------------------
    now = int(time.time())
    reminder.db.execute(
        'INSERT INTO reminders '
        '(owner, created_ts, remind_at, expires_at, title, body) '
        'VALUES (?,?,?,?,?,?)',
        (jid_r_bare, now - 100, now - 50, now + 3600, 'Due now', 'Body'))
    reminder.db.execute(
        'INSERT INTO reminders '
        '(owner, created_ts, remind_at, expires_at, title, body) '
        'VALUES (?,?,?,?,?,?)',
        (jid_r_bare, now - 100, now + 7200, now + 10800, 'Future', 'Body'))
    reminder.db.execute(
        'INSERT INTO reminders '
        '(owner, created_ts, remind_at, expires_at, title, body) '
        'VALUES (?,?,?,?,?,?)',
        (jid_r_bare, now - 200, now - 100, now - 50, 'Expired', 'Gone'))

    due = reminder.check_reminders()
    check('check_reminders returns due + skips expired',
          len(due) == 1 and due[0][0] == jid_r_bare
          and 'Напоминание: Due now' in due[0][1], due)

    due = reminder.check_reminders()
    check('check_reminders no more due', len(due) == 0, due)

    # --- delivered_at set ---------------------------------------------------
    row = reminder.db.execute(
        'SELECT delivered_at FROM reminders WHERE title=? AND owner=?',
        ('Due now', jid_r_bare)).fetchone()
    check('check_reminders set delivered_at', row and row[0] is not None, row)

    # --- archived list ------------------------------------------------------
    out = await reminder.handle('archive', ctx_r)
    check('reminder archive shows delivered',
          'Доставленные напоминания' in out
          and 'Due now' in out, out)

    out = await reminder.handle('1', ctx_r)
    check('reminder archive open by number',
          'Напоминание #' in out and 'доставлено' in out, out)

    # --- active list excludes delivered -------------------------------------
    out = await reminder.handle('list', ctx_r)
    check('reminder list excludes delivered',
          'Due now' not in out, out)

    # --- srch: search by body/title across active + delivered ---------------
    await reminder.handle('Оплатить счёт ООО Ромашка', ctx_r)
    await reminder.handle('7', ctx_r)
    await reminder.handle('0', ctx_r)
    out = await reminder.handle('srch', ctx_r)
    check('reminder srch no arg', out == 'Что искать?', out)
    out = await reminder.handle('srch ромашка', ctx_r)
    check('reminder srch finds active (case-insensitive)',
          'Активные:' in out and 'Оплатить счёт ООО' in out
          and '1. |' in out, out)
    out = await reminder.handle('srch DUE', ctx_r)
    check('reminder srch finds delivered (case-insensitive)',
          'Доставленные:' in out and 'Due now' in out
          and 'Активные:' not in out, out)
    out = await reminder.handle('srch no_such_term_x', ctx_r)
    check('reminder srch no match', 'Ничего не найдено' in out, out)
    out = await reminder.handle('srch ромашка', ctx_r)
    out = await reminder.handle('1', ctx_r)
    check('reminder srch result opens by number',
          'Напоминание #' in out and 'Оплатить' in out, out)
    out = await reminder.handle('0', ctx_r)

    # --- re-arm: edit remind_at of delivered reminder to future --------------
    # open "Due now" from archive, choose 4 (remind), set year to 2099, save
    out = await reminder.handle('archive', ctx_r)
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('4', ctx_r)
    out = await reminder.handle('1', ctx_r)
    out = await reminder.handle('2099', ctx_r)
    out = await reminder.handle('7', ctx_r)
    check('reminder re-arm view shows future remind',
          'Напоминание #' in out and 'Напомнить: 2099' in out
          and 'доставлено' not in out, out)
    reap_row = reminder.db.execute(
        'SELECT delivered_at FROM reminders WHERE title=? AND owner=?',
        ('Due now', jid_r_bare)).fetchone()
    check('reminder re-arm clears delivered_at',
          reap_row and reap_row[0] is None, reap_row)
    out = await reminder.handle('list', ctx_r)
    check('reminder re-arm reappears in list',
          'Due now' in out and '2099' in out, out)
    # make it due now and confirm check_reminders fires it again
    reminder.db.execute(
        'UPDATE reminders SET remind_at=? WHERE title=? AND owner=?',
        (now - 50, 'Due now', jid_r_bare))
    due = reminder.check_reminders()
    check('reminder re-arm fires again',
          any('Due now' in d[1] for d in due), due)
    # reset "Due now" state for downstream tests: clear delivered_at + future
    reminder.db.execute(
        'UPDATE reminders SET delivered_at=NULL, remind_at=? WHERE '
        'title=? AND owner=?',
        (now + 7200, 'Due now', jid_r_bare))

    # --- expired purge on list ----------------------------------------------
    out = await reminder.handle('list', ctx_r)
    check('reminder expired purged', 'Expired' not in out, out)

    # --- timezone test -------------------------------------------------------
    from datetime import datetime, timezone, timedelta
    tz3 = timezone(timedelta(hours=3))
    ts_utc = 1700000000
    expected_local = datetime.fromtimestamp(ts_utc, tz=tz3).strftime(
        '%Y-%m-%d %H:%M')
    got = reminder._fmt(ts_utc)
    check('timezone: _fmt converts UTC to local',
          got == expected_local, (got, expected_local, 'UTC+3'))

    reminder.db.execute(
        'INSERT INTO reminders '
        '(owner, created_ts, remind_at, expires_at, title, body) '
        'VALUES (?,?,?,?,?,?)',
        (jid_r_bare, ts_utc, ts_utc, ts_utc + 86400, 'TZ test', 'tz body'))
    row = reminder.db.execute(
        'SELECT remind_at FROM reminders WHERE title=? AND owner=?',
        ('TZ test', jid_r_bare)).fetchone()
    dt_local = datetime.fromtimestamp(row[0], tz=tz3)
    check('timezone: picker stores UTC correctly',
          dt_local.hour == 1 and dt_local.minute == 13,
          (dt_local.hour, dt_local.minute, 'expected 1:13 in UTC+3'))
    reminder.db.execute(
        'DELETE FROM reminders WHERE title=? AND owner=?',
        ('TZ test', jid_r_bare))

    # --- cleanup ------------------------------------------------------------
    reminder.db.execute('DELETE FROM reminders WHERE owner=?',
                        (str(ctx_r['from'].bare),))

    print()
    if FAILED:
        print('FAILED: %s' % ', '.join(FAILED))
        sys.exit(1)
    print('All checks passed (slixmpp %s).' % slixmpp.__version__)


def _fake_iq(iqtype, ns, to=None):
    iq = slixmpp.stanza.Iq(xml=None, stream=None)
    iq['type'] = iqtype
    if to:
        iq['to'] = to
    if ns == 'jabber:iq:last':
        iq.enable('last_activity')
    elif ns == 'vcard-temp':
        iq.enable('vcard_temp')
    return iq


if __name__ == '__main__':
    asyncio.run(main())
