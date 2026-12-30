"""End-to-end test of the hosted Partner Hub (Cloudflare Worker + Durable Object) running locally under `wrangler dev`.
Two real accounts in two browser sessions: the agency owner and the Unilever customer. Providers (Claude, Apify,
screenshots, email) run in stub mode. Usage: python3 test/hosted_e2e.py [base_url]"""
import json, os, re, sys, time, pathlib, traceback, hashlib
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).parent
NM = HERE / 'node_modules'
OUT = HERE / 'out-hosted'; OUT.mkdir(exist_ok=True)
FIX = HERE / 'fixtures'
BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://localhost:8787'
AG = ('owner@test.local', 'owner-pass-123')
CU = ('buyer@unilever.test', 'buyer-pass-123')
LIBMAP = {
    'pdf.js/3.11.174/pdf.min.js': NM / 'pdfjs-dist/build/pdf.min.js',
    'pdf.js/3.11.174/pdf.worker.min.js': NM / 'pdfjs-dist/build/pdf.worker.min.js',
    'jszip/3.10.1/jszip.min.js': NM / 'jszip/dist/jszip.min.js',
    'xlsx/0.18.5/xlsx.full.min.js': NM / 'xlsx/dist/xlsx.full.min.js',
}
results = []
class Fail(Exception):
    pass
def check(cond, label):
    results.append((bool(cond), label))
    print(('  PASS ' if cond else '  FAIL ') + label, flush=True)
    if not cond:
        raise Fail(label)

def make_fixtures():
    from PIL import Image, ImageDraw
    im = Image.new('RGB', (900, 1400), (245, 240, 230)); d = ImageDraw.Draw(im); d.text((40, 40), 'Moodboard: glow, summer, beach', fill=(20, 20, 20)); im.save(FIX / 'moodboard.png')
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(['Name', 'Instagram', 'Instagram followers', 'Instagram ER %', 'TikTok', 'TikTok followers', 'TikTok ER %', 'Type (nano/micro)'])
    ws.append(['Deniz Nano', '@deniz.nano', '34,9B', '3,1', None, None, None, 'nano'])
    ws.append(['Ada K.', 'https://www.instagram.com/ADA.KAYA/', None, None, None, None, None, None])
    wb.save(FIX / 'creators_tier.xlsx')
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(['Name', 'Instagram', 'Instagram followers', 'Instagram ER %'])
    ws.append(['Pct Er', '@pct.er', '25.000', '%3,8'])
    wb.save(FIX / 'creators_pct.xlsx')
    ws.append(['Name', 'Instagram', 'Instagram followers', 'Instagram ER %'])
    ws.append(['Er Ondalik', '@er.ondalik', '48.200', '4,375']); ws.append(['Er Buyuk', '@er.buyuk', '9000', '150']); ws.append(['Er Eksi', '@er.eksi', '9000', '-2'])
    wb.save(FIX / 'creators_er.xlsx')

def main():
    make_fixtures()
    errors = []
    with sync_playwright() as pw:
        exe = os.environ.get('PW_CHROMIUM') or ('/opt/pw-browsers/chromium-1194/chrome-linux/chrome' if os.path.exists('/opt/pw-browsers/chromium-1194/chrome-linux/chrome') else None)
        browser = pw.chromium.launch(executable_path=exe, args=['--no-sandbox']) if exe else pw.chromium.launch(args=['--no-sandbox'])
        def new_ctx(tag):
            ctx = browser.new_context(viewport={'width': 1360, 'height': 900}, accept_downloads=True)
            def route(r):
                url = r.request.url
                for k, v in LIBMAP.items():
                    if url.endswith(k):
                        return r.fulfill(status=200, body=v.read_bytes(), headers={'content-type': 'application/javascript', 'access-control-allow-origin': '*'})
                if 'fonts.googleapis.com' in url or 'fonts.gstatic.com' in url:
                    return r.fulfill(status=200, body='', headers={'content-type': 'text/css'})
                try:
                    return r.continue_() if url.startswith(BASE) else r.abort()
                except Exception as e:  # a page-level route (PH-024 sync hold) may have handled it first
                    if 'already handled' not in str(e): raise
            ctx.route('**/*', route)
            page = ctx.new_page()
            page.on('pageerror', lambda e: errors.append(tag + ' pageerror: ' + str(e)))
            page.on('console', lambda m: errors.append(tag + ' console.' + m.type + ': ' + m.text) if m.type == 'error' else None)
            return ctx, page
        A_ctx, A = new_ctx('agency')
        B_ctx, B = new_ctx('customer')

        def btn(page, name, exact=False):
            return page.get_by_role('button', name=name, exact=exact)
        def toast(page, text, timeout=10000):
            page.wait_for_selector('.toast:has-text("%s")' % text, timeout=timeout)
        def shot(page, name):
            page.screenshot(path=str(OUT / (name + '.png')), full_page=True)
        def fin(page, label):
            return page.locator('button:has-text("%s") + input[type=file]' % label).first
        def nav(page, h):
            page.evaluate('h => { location.hash = h; }', h); page.wait_for_timeout(350)
        def api(page, path, body=None):
            return page.evaluate('async ([p, b]) => { const r = await fetch(p, b ? { method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(b) } : {}); let j = null; try { j = await r.json(); } catch (e) {} return { status: r.status, body: j }; }', [path, body])
        def state(page):
            r = api(page, '/api/db/sync?since=0')['body']
            out = {}
            for d in r['docs']:
                col, _, did = d['path'].partition('/')
                out.setdefault(col, {})[did] = d['data']
            return out
        def login(page, who):
            page.goto(BASE + '/')
            page.wait_for_url(re.compile(r'/login'), timeout=10000)
            page.fill('#in-email', who[0]); page.fill('#in-pw', who[1])
            page.click('#in button[type=submit]')
            page.wait_for_function('() => location.pathname === "/" && !document.querySelector(".boot")', timeout=15000)
            page.wait_for_timeout(700)

        try:
            print('1. Sign-in page and accounts', flush=True)
            A.goto(BASE + '/')
            A.wait_for_url(re.compile(r'/login'), timeout=10000)
            check(A.locator('h2:has-text("Sign in")').count() == 1, 'signed-out visitor is sent to the sign-in page')
            A.fill('#in-email', AG[0]); A.fill('#in-pw', 'wrong-password'); A.click('#in button[type=submit]')
            A.wait_for_selector('#m:has-text("not correct")')
            check(True, 'wrong password refused with a clear message')
            hdr = A.evaluate('async () => (await fetch("/")).headers.get("content-security-policy")')
            check(hdr and "frame-ancestors 'none'" in hdr, 'HTML served with a content security policy')
            login(A, AG)
            check(A.locator('h1:has-text("Overview")').count() == 1, 'agency owner lands on Overview')
            check(A.locator('.nav-btn:has-text("Unilever")').count() == 1, 'seeded Unilever partnership is listed')
            check(A.locator('.nav-btn:has-text("Finance")').count() == 1, 'owner sees Finance')
            st = state(A)
            PID = [k for k, v in st['partnerships'].items() if v['name'] == 'Unilever'][0]
            shot(A, 'h01_overview')

            print('2. Uploads: checksum, verify, text + image reading', flush=True)
            nav(A, '#p.' + PID + '.overview'); A.wait_for_selector('h1:has-text("Unilever")')
            fin(A, 'Upload debrief').set_input_files(str(FIX / 'debrief.pdf'))
            toast(A, 'Partnership summary updated', 30000)
            st = state(A)
            f = [v for v in st['files'].values() if v['folder'] == 'Partnership Documents']
            sha = hashlib.sha256((FIX / 'debrief.pdf').read_bytes()).hexdigest()
            check(len(f) == 1 and f[0]['sha256'] == sha and f[0]['verified'] is True and f[0]['status'] == 'active', 'debrief stored on the server, SHA-256 matches, read back and verified')
            blob = A.evaluate('async id => { const r = await fetch("/_blob/" + id); const b = new Uint8Array(await r.arrayBuffer()); const h = await crypto.subtle.digest("SHA-256", b); return Array.from(new Uint8Array(h)).map(x => x.toString(16).padStart(2, "0")).join(""); }', f[0]['assetId'])
            check(blob == sha, 'stored bytes on the server hash to the same SHA-256')
            ft = api(A, '/api/db/doc?path=filetext/' + [k for k, v in st['files'].items() if v['folder'] == 'Partnership Documents'][0])['body']
            check(ft['exists'] and 'DEBRIEF-MARKER' in ft['data']['text'], 'PDF text extracted and indexed on the server')
            fin(A, 'Add supporting materials').set_input_files(str(FIX / 'moodboard.png'))
            A.wait_for_selector('.fitem:has-text("moodboard.png") .fmeta:has-text("verified")', timeout=15000)
            A.locator('button:has-text("Regenerate"), button:has-text("Update summary"), button:has-text("Summarize")').first.click()
            A.wait_for_function('() => document.body.innerText.includes("Images read: 1")', timeout=30000)
            check(True, 'image document sent to Claude for reading (vision) together with the PDF text')
            check(A.locator('text=Text marker: seen').count() >= 1, 'Claude received the extracted debrief text')
            shot(A, 'h02_partnership')

            print('3. Agreements, brands, project', flush=True)
            A.click('.tab:has-text("Agreements")')
            btn(A, 'Master agreement to be delivered').click(); toast(A, 'Marked as to be delivered')
            for b in ['Vaseline', 'Elidor']:
                A.locator('input[placeholder^="Brand name"]').first.fill(b); A.keyboard.press('Enter'); toast(A, b + ' added')
            fin(A, 'Upload signed agreement').set_input_files(str(FIX / 'msa_signed.pdf')); toast(A, 'Signed agreement uploaded', 15000)
            A.wait_for_timeout(500)
            check(A.locator('.banner.crit:has-text("not been uploaded")').count() == 0, 'red banner gone after the signed MSA upload')
            btn(A, 'New project').first.click()
            A.fill('#pj-name', 'Summer Glow'); A.select_option('#pj-msa', index=1)
            A.click('.modal .opt:has-text("Vaseline")'); A.click('.modal .opt:has-text("Elidor")')
            btn(A, 'Add deliverable').click(); A.click('.modal .pop button:has-text("Content")'); A.click('.modal .pop button:has-text("Instagram")')
            A.locator('.modal .sub-card input[inputmode="numeric"]').first.fill('3')
            btn(A, 'Add platform').click(); A.click('.modal .pop button:has-text("TikTok")')
            btn(A, 'Add deliverable').click(); A.click('.modal .pop button:has-text("Creator")')
            A.locator('.modal .sub-card:has-text("Creators") input').first.fill('2')
            A.locator('.modal button:has-text("Upload project protocol") + input[type=file]').set_input_files(str(FIX / 'protocol.pdf'))
            btn(A, 'Create project').click(); A.wait_for_selector('h1:has-text("Summer Glow")')
            toast(A, 'Project summary updated', 30000)
            check(A.locator('.ps-text:has-text("Protocol marker: seen")').count() == 1, 'project protocol uploaded at creation, read and summarized at the top of the project')
            st = state(A); PRID = [k for k, v in st['projects'].items() if v['name'] == 'Summer Glow'][0]

            print('4. Masterfile with Apify lookup and manual ER override', flush=True)
            btn(A, 'Create Masterfile').click(); A.wait_for_selector('button:has-text("Add influencer")')
            btn(A, 'Add influencer').click()
            A.fill('#inf-name', 'Elif Yilmaz'); A.click('.modal .opt:has-text("Instagram")'); A.fill('#inf-h-instagram', 'https://www.instagram.com/elif.yilmaz/')
            A.click('#inf-fetch-instagram'); toast(A, 'Instagram: 48.2K followers')
            check(A.input_value('#inf-f-instagram') == '48200' and A.input_value('#inf-e-instagram') == '4.37', 'Fetch fills followers 48200 and ER 4.37 from Apify')
            check(A.locator('.modal .mini-tag:has-text("auto")').count() == 2, 'both values marked as fetched automatically')
            A.fill('#inf-e-instagram', '5.1')
            check(A.locator('.modal .mini-tag:has-text("manual")').count() == 1, 'ER typed by hand is marked manual')
            check(A.locator('.modal button:has-text("Use fetched values")').count() == 1, 'fetched value still offered next to the manual one')
            btn(A, 'Add to masterfile').click(); toast(A, 'Elif Yilmaz added')
            btn(A, 'Add influencer').click()
            A.fill('#inf-name', 'Mert Kaya'); A.click('.modal .opt:has-text("Instagram")'); A.fill('#inf-h-instagram', '@mertkaya'); A.click('.modal .opt:has-text("TikTok")'); A.fill('#inf-h-tiktok', 'mert.tt')
            A.click('#inf-fetch-instagram'); toast(A, 'Instagram: 48.2K'); A.click('#inf-fetch-tiktok'); toast(A, 'TikTok: 23.4K')
            btn(A, 'Add to masterfile').click(); toast(A, 'Mert Kaya added')
            print('4b. Post links and invalid usernames never become a username (PH-058, PH-055)', flush=True)
            btn(A, 'Add influencer').click()
            A.fill('#inf-name', 'Link Test'); A.click('.modal .opt:has-text("Instagram")'); A.click('.modal .opt:has-text("TikTok")')
            for link in ['https://www.instagram.com/reel/C9xYz12AbCd/?igsh=MTZ3b2', 'instagram.com/p/DAbc123xyz/', 'https://www.instagram.com/tv/CXyz/', '@reel']:
                A.fill('#inf-h-instagram', link)
                check(A.locator('#inf-hw-instagram:has-text("This is a post link")').count() == 1 and A.locator('#inf-fetch-instagram').is_disabled(), 'Instagram %s: post-link warning, Fetch disabled' % link)
            A.press('#inf-h-instagram', 'Enter'); toast(A, 'This is a post link')
            check(A.input_value('#inf-f-instagram') == '', 'Enter on a post link does not fetch anything')
            shot(A, 'h04b_reel_link')
            A.fill('#inf-h-instagram', 'https://www.instagram.com/stories/elif.yilmaz/3456789012345/')
            check(A.locator('#inf-hw-instagram').count() == 0, 'story link: no warning')
            A.click('#inf-fetch-instagram'); toast(A, 'Instagram: 48.2K followers')
            A.wait_for_function('() => document.querySelector("#inf-h-instagram").value === "elif.yilmaz"', timeout=5000)
            check(A.input_value('#inf-h-instagram') == 'elif.yilmaz', 'story link: the username after /stories/ is used (%s)' % A.input_value('#inf-h-instagram'))
            A.fill('#inf-h-tiktok', 'https://www.tiktok.com/@mert.tt/video/7311111111111111111?lang=tr')
            A.click('#inf-fetch-tiktok'); toast(A, 'TikTok: 23.4K')
            A.wait_for_function('() => document.querySelector("#inf-h-tiktok").value === "mert.tt"', timeout=5000)
            check(A.input_value('#inf-h-tiktok') == 'mert.tt', 'TikTok video link: only the username is used')
            A.fill('#inf-h-tiktok', 'https://vm.tiktok.com/ZMabc123/')
            check(A.locator('#inf-hw-tiktok:has-text("This is a post link")').count() == 1 and A.locator('#inf-fetch-tiktok').is_disabled(), 'vm.tiktok.com short link: warning, Fetch disabled')
            A.fill('#inf-h-tiktok', 'mert.tt'); A.fill('#inf-h-instagram', 'şule.çağlar')
            check(A.locator('#inf-hw-instagram:has-text("Not allowed: ş ç ğ")').count() == 1, 'Turkish letters: warning names them (%s)' % (A.locator('#inf-hw-instagram').inner_text() if A.locator('#inf-hw-instagram').count() else 'none'))
            btn(A, 'Add to masterfile').click(); toast(A, 'Enter the Instagram username')
            check(not any(v['name'] == 'Link Test' for v in state(A)['influencers'].values()), 'a creator with an invalid username is not saved')
            shot(A, 'h04b_turkish_letters')
            A.click('.modal button:has-text("Cancel")'); A.wait_for_selector('.modal', state='detached')
            for h in ['reel', 'p', 'tv', 'stories', 'explore', 'Reel']:
                r = api(A, '/api/social/profile', {'platform': 'instagram', 'handle': h})
                check(r['status'] == 400, 'server refuses username %r (%s)' % (h, r['status']))
            r = api(A, '/api/social/profiles', {'platform': 'tiktok', 'handles': ['p', 'reel']})
            check(r['status'] == 400, 'batch lookup refuses post-link words (%s)' % r['status'])
            import openpyxl
            wb = openpyxl.Workbook(); ws = wb.active
            for row in [['Name', 'Instagram', 'TikTok'], ['Reel Row', 'https://www.instagram.com/reel/C9xYz12AbCd/', ''], ['Short Row', '', 'https://vm.tiktok.com/ZMabc123/'], ['Sule', '@test.00.şule', ''], ['Good Row', 'https://www.instagram.com/stories/good.row/123/', 'https://www.tiktok.com/@good.tt/video/1']]:
                ws.append(row)
            wb.save(FIX / 'links.xlsx')
            A.click('#mf-import'); A.wait_for_selector('.modal:has-text("Import influencers")')
            A.locator('.modal button:has-text("Choose Excel or CSV") + input[type=file]').set_input_files(str(FIX / 'links.xlsx'))
            A.wait_for_selector('#imp-table')
            row = lambda n: A.locator('#imp-table tr:has-text("%s")' % n)
            check(row('Reel Row').locator('.badge:has-text("Post link")').count() == 1 and row('Short Row').locator('.badge:has-text("Post link")').count() == 1, 'import: Instagram reel link and TikTok short link rows marked Post link')
            check(row('Sule').locator('.badge:has-text("Invalid username")').count() == 1 and 'Not allowed: ş' in row('Sule').inner_text(), 'import: Turkish letter row marked Invalid username and names the letter')
            check(row('Good Row').locator('.badge:has-text("Ready")').count() == 1 and '@good.row' in row('Good Row').inner_text() and '@good.tt' in row('Good Row').inner_text(), 'import: story and TikTok video links read as usernames, row ready')
            check(A.locator('#imp-table .badge:has-text("Ready")').count() == 1, 'import: only the valid row is ready')
            shot(A, 'h04b_import_links')
            A.click('.modal button:has-text("Cancel")'); A.wait_for_selector('.modal', state='detached')
            st = state(A)
            elif_ = [v for v in st['influencers'].values() if v['name'] == 'Elif Yilmaz'][0]['platforms']['instagram']
            check(elif_['er'] == 5.1 and elif_['erSource'] == 'manual' and elif_['fetched']['er'] == 4.37 and elif_['followers'] == 48200 and elif_['fSource'] == 'apify', 'stored: manual ER 5.1, fetched ER 4.37 kept for reference, followers from Apify')
            A.wait_for_selector('tr:has-text("Elif Yilmaz") .mini-tag:has-text("manual")')
            check(True, 'masterfile shows the manual ER marker to the agency')
            A.click('#mf-refresh'); toast(A, 'Stats updated for 3 profiles')
            st = state(A)
            elif_ = [v for v in st['influencers'].values() if v['name'] == 'Elif Yilmaz'][0]['platforms']['instagram']
            check(elif_['er'] == 5.1, 'refreshing stats keeps the manual ER')
            btn(A, re.compile('Submit for review')).click(); toast(A, 'Masterfile submitted')
            shot(A, 'h04_masterfile')

            print('5. Unilever in a second session', flush=True)
            login(B, CU)
            check(B.locator('.nav-btn:has-text("Unilever")').count() == 1 and B.locator('.nav-btn:has-text("Finance")').count() == 0 and B.locator('.nav-btn:has-text("Team")').count() == 0, 'customer sees Unilever, no Finance or Team')
            bst = state(B)
            check(set(bst.keys()) <= {'settings', 'partnerships', 'projects', 'influencers', 'files', 'invites', 'members', 'audit'}, 'customer receives only their collections: %s' % sorted(bst.keys()))
            binf = [v for v in bst['influencers'].values() if v['name'] == 'Elif Yilmaz'][0]['platforms']['instagram']
            check(binf['er'] == 5.1 and 'fetched' not in binf and 'erSource' not in binf, 'customer sees ER 5.1 without the agency-internal source or fetched value')
            check(all(not (v.get('summary') or {}).get('data', {}).get('budget') for v in bst['partnerships'].values()), 'budget line of the summary is hidden from the customer')
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'finance/' + PID, 'data': {'totalBudget': 1}})
            check(r['status'] == 403, 'customer write to finance refused by the server (%s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'projects/' + PRID, 'data': {'name': 'Hacked'}})
            check(r['status'] == 403, 'customer cannot rename a project')
            iid = [k for k, v in bst['influencers'].items() if v['name'] == 'Mert Kaya'][0]
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/' + iid, 'data': {'platforms': {'instagram': {'followers': 1}}}})
            check(r['status'] == 403, 'customer cannot change creator numbers')
            r = api(B, '/api/assets', None)
            check(r['status'] == 403, 'customer cannot list storage')
            nav(B, '#j.' + PRID + '.masterfile'); B.wait_for_selector('text=In customer review')
            check(B.locator('.ps-text').count() == 1 and B.locator('button:has-text("Upload project protocol"), button:has-text("Add protocol files")').count() == 0, 'customer reads the project summary but cannot change the protocol')
            check(B.locator('.mini-tag').count() == 0, 'no source markers in the customer view')
            B.locator('tr:has-text("Elif Yilmaz") button:has-text("Approve")').click(); toast(B, 'Elif Yilmaz approved')
            B.locator('tr:has-text("Mert Kaya") button:has-text("Comment")').click()
            B.fill('textarea[aria-label="What should change about this creator?"]', 'Please add a second TikTok creator instead.')
            btn(B, 'Request change').click(); B.wait_for_selector('text=Changes requested')
            shot(B, 'h05_customer_masterfile')
            nav(A, '#j.' + PRID + '.masterfile')
            A.wait_for_selector('tr:has-text("Mert Kaya") .badge:has-text("Changes requested")', timeout=10000)
            check(True, 'agency sees the customer decision live, without reloading')

            print('6. Resolve, resubmit, final approval', flush=True)
            A.locator('tr:has-text("Mert Kaya") button:has-text("comment")').first.click()
            btn(A, 'Mark resolved').click(); toast(A, 'Comment resolved')
            btn(A, re.compile('Resubmit for review')).click(); toast(A, 'Masterfile resubmitted')
            B.wait_for_selector('text=round 2', timeout=10000)
            B.locator('tr:has-text("Mert Kaya") button:has-text("Approve")').click(); toast(B, 'Mert Kaya approved')
            btn(B, 'Final approval').click(); B.wait_for_selector('.modal')
            # The default project scope asks for more creators than the two listed here (PH-050): the window says so and asks for a tick.
            if B.locator('#confirm-ack').count():
                check('requested' in B.locator('#confirm-note').inner_text(), 'PH-050: Summer Glow is below its creator scope; the window names it (%s)' % B.locator('#confirm-note').inner_text()[:100])
                B.check('#confirm-ack')
            B.locator('.modal button:has-text("Final approval")').click()
            B.wait_for_selector('text=Final approval ·', timeout=10000)
            check(state(A)['projects'][PRID]['masterfile']['status'] == 'approved', 'final approval stored on the server')

            print('7. Assignment with quantities, visible to the customer', flush=True)
            nav(A, '#j.' + PRID + '.match'); A.wait_for_selector('text=Assignment plan')
            row = A.locator('tr:has-text("Elif Yilmaz")'); row.locator('select').select_option('instagram:reels'); row.locator('input[type=number]').fill('2'); row.locator('button:has-text("Assign")').click(); toast(A, '2× Instagram Reels assigned to Elif Yilmaz')
            row = A.locator('tr:has-text("Mert Kaya")'); row.locator('select').select_option('tiktok:post'); row.locator('button:has-text("Assign")').click(); toast(A, '1× TikTok Post assigned to Mert Kaya')
            nav(B, '#j.' + PRID + '.match'); B.wait_for_selector('text=Assignment plan')
            txt = B.locator('.card:has-text("Assignment plan")').inner_text()
            check('Elif Yilmaz' in txt and 'Mert Kaya' in txt and 'Assigned / target' in txt, 'customer sees who got how many of which content')
            check(B.locator('button:has-text("Assign")').count() == 0, 'customer cannot assign')
            shot(B, 'h07_customer_plan')

            print('8. Preview review, submission with automatic screenshot', flush=True)
            nav(A, '#j.' + PRID + '.review'); A.wait_for_selector('text=Submit preview')
            for i in range(3):
                A.wait_for_function('n => Array.from(document.querySelectorAll("tbody button")).filter(b => b.textContent.includes("Submit preview")).length === n', arg=3 - i, timeout=10000)
                A.locator('button:has-text("Submit preview")').first.click(); A.fill('#pv-url', 'https://drive.google.com/file/d/x%d' % i); btn(A, 'Send for approval').click(); toast(A, 'Preview sent')
                A.wait_for_selector('.modal', state='detached', timeout=10000)
            nav(B, '#j.' + PRID + '.review'); B.wait_for_selector('text=Open preview')
            B.wait_for_function('() => Array.from(document.querySelectorAll("tbody button")).filter(b => b.textContent.includes("Approve")).length === 3', timeout=10000)
            for k in range(3):
                B.locator('tbody button:has-text("Approve")').first.click(); toast(B, 'Content approved')
                B.wait_for_function('n => Array.from(document.querySelectorAll("tbody button")).filter(b => b.textContent.includes("Approve")).length === n', arg=2 - k, timeout=10000)
            nav(A, '#j.' + PRID + '.submission'); A.wait_for_selector('button:has-text("Content submitted")')
            A.locator('tr:has-text("Elif Yilmaz") button:has-text("Content submitted")').first.click()
            A.fill('#pub-url', 'https://www.instagram.com/reel/abc1/')
            A.click('#pub-capture'); toast(A, 'Screenshot captured', 20000)
            A.wait_for_selector('.modal img[alt="Screenshot preview"]')
            btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=20000)
            st = state(A)
            shots = [v for v in st['files'].values() if v['folder'] == 'Content Screenshots']
            check(len(shots) == 1 and shots[0]['verified'] and re.match(r'^Unilever_Vaseline-Elidor_SummerGlow_elif\.yilmaz_IG-Reels_\d{8}\.png$', shots[0]['name']), 'captured screenshot stored, verified and named %s' % (shots[0]['name'] if shots else None))
            A.locator('tr:has-text("Mert Kaya") button:has-text("Content submitted")').first.click()
            A.fill('#pub-url', 'https://www.tiktok.com/@mert.tt/video/123')
            A.locator('.modal input[type=file]').set_input_files(str(FIX / 'shot1.png')); A.wait_for_selector('.modal img[alt="Screenshot preview"]')
            btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=20000)
            B.wait_for_timeout(800); nav(B, '#j.' + PRID + '.submission'); B.wait_for_selector('img.thumb')
            ok = B.evaluate('async () => { const i = document.querySelector("img.thumb"); const r = await fetch(i.src); return r.status; }')
            check(ok == 200, 'customer can open the screenshot of their own content')

            print('9. Performance: public metrics and report reading', flush=True)
            nav(A, '#j.' + PRID + '.performance'); A.wait_for_selector('text=Performance data by creator')
            btn(A, 'Refresh public metrics').click(); toast(A, 'Public metrics updated for 2 pieces')
            st = state(A)
            perf = [a.get('perf') for v in st['influencers'].values() for a in (v.get('assignments') or {}).values() if a.get('perf')]
            check(len(perf) == 2 and all(p['views'] == 88000 for p in perf) and all('public' in p['source'] for p in perf), 'views/likes read from the live posts and saved')
            shr = {a['platform']: (a.get('perf') or {}).get('shares') for v in st['influencers'].values() for a in (v.get('assignments') or {}).values() if a.get('perf')}
            check(shr.get('instagram') == 35 and shr.get('tiktok') == 60, 'PH-018: Instagram shares read from sharesCount (35), TikTok from shareCount (60): %s' % shr)
            A.wait_for_selector('table.tbl tr:has-text("Elif Yilmaz") td:text-is("4,255")', timeout=10000)
            check(True, 'PH-018: Performance creators table counts the Instagram shares in engagements (4,100 + 120 + 35 = 4,255)')
            A.locator('tr:has-text("Elif Yilmaz") button:has-text("Update data")').click()
            A.locator('.modal button:has-text("Add files") + input[type=file]').set_input_files([str(FIX / 'report.xlsx'), str(FIX / 'shot0.png')])
            btn(A, 'Read with Claude').click(); toast(A, 'Numbers read', 20000)
            btn(A, 'Save data').click(); A.wait_for_selector('.modal', state='detached', timeout=20000)
            st = state(A)
            check(len([v for v in st['files'].values() if v['folder'] == 'Performance Data']) == 2, 'report files filed under Performance Data')
            nav(B, '#j.' + PRID + '.performance'); B.wait_for_selector('.kpi:has-text("Views")')
            check(B.locator('button:has-text("Refresh public metrics")').count() == 0, 'customer sees results but cannot refresh')
            shot(B, 'h09_customer_performance')
            nav(A, '#d.all'); A.wait_for_selector('h1:has-text("Dashboards")')
            check(A.locator('.kpi:has-text("Unique influencers") .v').inner_text() == '2', 'dashboard: 2 unique influencers')
            check(A.locator('.kpi:has-text("Views") .v').first.inner_text() not in ('—', '0'), 'dashboard: views consolidated (%s)' % A.locator('.kpi:has-text("Views") .v').first.inner_text())
            # A metric no source reported (TikTok public data has no reach) is unknown, not zero: '—' on screen, empty in the CSV.
            mert = A.locator('#dash-creators tbody tr:has-text("Mert Kaya") td'); elif_ = A.locator('#dash-creators tbody tr:has-text("Elif Yilmaz") td')
            check(mert.nth(7).inner_text() == '88,000' and mert.nth(8).inner_text() == '—', 'dashboard: public-only TikTok piece shows Reach — not 0 (views %s, reach %s)' % (mert.nth(7).inner_text(), mert.nth(8).inner_text()))
            check(elif_.nth(8).inner_text() == '40,000', 'dashboard: reach from the report still summed (%s)' % elif_.nth(8).inner_text())
            ikpi = A.locator('.kpi:has-text("Impressions")')
            check(ikpi.locator('.v').inner_text() == '—' and ikpi.locator('.s').inner_text() == 'no data', 'dashboard: Impressions KPI without any data shows — and "no data" (%s / %s)' % (ikpi.locator('.v').inner_text(), ikpi.locator('.s').inner_text()))
            with A.expect_download() as dl:
                btn(A, 'Export CSV').click()
            import csv as _csv, io as _io
            rows = list(_csv.reader(_io.StringIO(open(dl.value.path(), encoding='utf-8-sig').read())))
            hdr = rows[0]; mrow = next(r for r in rows if r and r[0] == 'Mert Kaya')
            check(mrow[hdr.index('Views')] == '88000' and mrow[hdr.index('Reach')] == '', 'dashboard CSV: unknown reach is an empty cell, not 0 (%s)' % mrow[hdr.index('Reach')])
            nav(B, '#dashboards'); B.wait_for_selector('#dash-creators tbody tr:has-text("Mert Kaya")')
            bm = B.locator('#dash-creators tbody tr:has-text("Mert Kaya") td')
            check(bm.nth(8).inner_text() == '—' and B.locator('.kpi:has-text("Impressions") .v').inner_text() == '—', 'customer sees the same — for unknown reach and impressions')
            nav(B, '#dashboards'); B.wait_for_selector('h1:has-text("Dashboards")')
            check(B.locator('.kpi:has-text("Unique influencers") .v').inner_text() == '2', 'customer sees the same dashboard for their projects')
            check(B.locator('.mini-tag').count() == 0, 'no agency-internal markers on the customer dashboard')
            shot(A, 'h09b_dashboard')
            # Secondary text (--text-3) passes WCAG AA (4.5:1) on every panel colour in both themes; login.html uses the same tokens.
            def lum(h):
                c = [int(h.strip().lstrip('#')[i:i + 2], 16) / 255 for i in (0, 2, 4)]
                c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
                return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
            def ratio(a, b):
                la, lb = sorted([lum(a), lum(b)], reverse=True); return (la + 0.05) / (lb + 0.05)
            TOK = '(t) => { const r = document.documentElement; const old = r.getAttribute("data-theme"); if (t) r.setAttribute("data-theme", t); else r.removeAttribute("data-theme"); const cs = getComputedStyle(r); const o = {}; ["--bg", "--surface", "--surface-2", "--sunken", "--raised", "--text-2", "--text-3"].forEach(k => { o[k] = cs.getPropertyValue(k).trim(); }); if (old) r.setAttribute("data-theme", old); else r.removeAttribute("data-theme"); return o; }'
            app_tok = {}
            for theme in ('dark', 'light'):
                tk = A.evaluate(TOK, None if theme == 'dark' else 'light'); app_tok[theme] = tk
                worst = min(ratio(tk['--text-3'], tk[k]) for k in ('--bg', '--surface', '--surface-2', '--sunken', '--raised') if tk[k])
                check(worst >= 4.5 and ratio(tk['--text-2'], tk['--bg']) > ratio(tk['--text-3'], tk['--bg']), '%s theme: text-3 %s is at least 4.5:1 on every panel (worst %.2f) and stays dimmer than text-2' % (theme, tk['--text-3'], worst))
            L_ctx, L = new_ctx('login'); L.goto(BASE + '/login'); L.wait_for_selector('form')
            for theme in ('dark', 'light'):
                lt = L.evaluate(TOK, None if theme == 'dark' else 'light')
                check(lt['--text-3'].lower() == app_tok[theme]['--text-3'].lower(), 'login page %s theme uses the same text-3 (%s)' % (theme, lt['--text-3']))
            L_ctx.close()
            nav(A, '#j.' + PRID + '.match'); A.wait_for_timeout(500)
            for theme in ('dark', 'light'):
                A.evaluate('(t) => { if (t) document.documentElement.setAttribute("data-theme", t); else document.documentElement.removeAttribute("data-theme"); }', None if theme == 'dark' else 'light')
                shot(A, 'h09c_text3_desktop_' + theme)
                A.set_viewport_size({'width': 390, 'height': 844}); A.wait_for_timeout(300); shot(A, 'h09c_text3_mobile_' + theme)
                A.set_viewport_size({'width': 1360, 'height': 900})
            A.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")

            print('10. Finance is owner-only on the server', flush=True)
            nav(A, '#p.' + PID + '.finance'); A.wait_for_selector('text=Start finance tracking')
            A.fill('#fin-budget', '1.250.000'); btn(A, 'Start tracking').click(); toast(A, 'Finance tracking started')
            check(state(A)['finance'][PID]['totalBudget'] == 1250000, 'finance saved for the owner')
            check('finance' not in state(B), 'customer sync contains no finance')
            r = api(B, '/api/db/doc?path=finance/' + PID)['body']
            check(r['exists'] is False, 'direct read of finance by the customer returns nothing')

            print('11. Invitation by email, account creation with the code', flush=True)
            nav(A, '#p.' + PID + '.members'); A.wait_for_selector('text=Customer members')
            btn(A, 'Invite members').click(); A.fill('#inv-emails', 'Ayse@Unilever.test'); btn(A, re.compile('Create 1 invitation')).click()
            A.wait_for_selector('.codebox'); code = A.locator('.modal .codebox').inner_text()
            inv_text = A.locator('.modal pre.inv').inner_text()
            check('/login?code=' in inv_text and code in inv_text, 'invitation text carries the sign-up link with the code')
            A.locator('.modal button:has-text("Send email")').click(); A.wait_for_selector('.modal .badge:has-text("Emailed")')
            check(any(v.get('emailedAt') for v in state(A)['invites'].values() if v['email'] == 'ayse@unilever.test'), 'invitation emailed and recorded')
            btn(A, 'Done').click()
            le = api(A, '/api/test/last-email')['body'] or {}
            check(le.get('to') == ['ayse@unilever.test'] and le.get('body') == inv_text and le.get('subject', '').startswith('Your invitation to'), 'PH-075: the server built the same invitation text the agency saw')
            # PH-075: the brand admin cannot put its own subject, text or link into an email sent by the server.
            r = api(B, '/api/email', {'to': ['ayse@unilever.test'], 'subject': 'QA75 verify your account', 'body': 'QA75 click https://evil.test/x'})
            check(r['status'] == 400, 'PH-075: the old free-text request shape is refused (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'invites/qa75inv', 'data': {'email': 'kimse@ornek-dis.test', 'accountType': 'customer', 'accountId': PID, 'role': 'member', 'access': 'view', 'status': 'pending', 'codeHash': hashlib.sha256(b'qa75inv:QAQAQ75757').hexdigest(), 'createdAt': '2026-12-18T10:00:00.000Z'}})
            check(r['status'] == 200, 'PH-075: the brand admin opened an invitation for an outside address (got %s)' % r['status'])
            r = api(B, '/api/email', {'invite': 'qa75inv', 'code': 'QAQAQ-75757', 'subject': 'QA75 verify your account', 'body': 'QA75 click https://evil.test/x', 'text': 'QA75', 'html': '<a href="https://evil.test">QA75</a>'})
            le = api(A, '/api/test/last-email')['body'] or {}
            check(r['status'] == 200 and le.get('to') == ['kimse@ornek-dis.test'], 'PH-075: the brand admin can email its own invitation (got %s)' % r['status'])
            check('QA75' not in json.dumps(le) and 'evil.test' not in json.dumps(le) and le.get('subject') == 'Your invitation to Games Medya Partner Hub (' + state(A)['partnerships'][PID]['name'] + ')', 'PH-075: subject and text come from the server template only')
            check(BASE + '/login?code=QAQAQ-75757' in le.get('body', ''), 'PH-075: the only link is the app sign-up link')
            r = api(B, '/api/email', {'invite': 'qa75inv', 'code': 'ZZZZZ-ZZZZZ'})
            check(r['status'] == 400, 'PH-075: a wrong code is refused (got %s)' % r['status'])
            def api_status(page, path, body):  # outside the page: the expected 429/404 must not count as console errors (CI exits 1 on them)
                return page.request.post(BASE + path, data=json.dumps(body), headers={'content-type': 'application/json'}).status
            codes = [api_status(B, '/api/email', {'invite': 'qa75inv', 'code': 'QAQAQ-75757'}) for _ in range(3)]
            check(codes == [200, 200, 429], 'PH-075: at most 3 emails per invitation per hour (%s)' % codes)
            st404 = api_status(B, '/api/email', {'invite': 'seed-missing', 'code': 'QAQAQ-75757'})
            check(st404 == 404, 'PH-075: an unknown invitation is refused (got %s)' % st404)
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'invites/qa75inv', 'data': {'status': 'revoked', 'revokedAt': '2026-12-18T10:05:00.000Z'}})
            check(r['status'] == 200, 'PH-075: test invitation revoked (got %s)' % r['status'])
            r = api(A, '/api/email', {'invite': 'qa75inv', 'code': 'QAQAQ-75757'})
            check(r['status'] == 400, 'PH-075: a revoked invitation cannot be emailed (got %s)' % r['status'])
            C_ctx, C = new_ctx('invitee')
            C.goto(BASE + '/login?code=' + code + '&email=ayse%40unilever.test')
            check(C.input_value('#up-code') == code and C.input_value('#up-email') == 'ayse@unilever.test', 'sign-up form pre-filled from the invitation link')
            C.fill('#up-name', 'Ayse Unilever'); C.fill('#up-pw', 'short'); C.click('#up button[type=submit]'); C.wait_for_selector('#m:has-text("at least 10")')
            C.fill('#up-pw', 'ayse-pass-12345'); C.fill('#up-code', 'AAAAA-BBBBB'); C.click('#up button[type=submit]'); C.wait_for_selector('#m:has-text("does not match")')
            C.fill('#up-code', code); C.click('#up button[type=submit]')
            C.wait_for_function('() => location.pathname === "/" && !document.querySelector(".boot")', timeout=15000); C.wait_for_timeout(800)
            check(C.locator('.nav-btn:has-text("Unilever")').count() == 1, 'invitee created an account with the code and landed in Unilever')
            inv = [v for v in state(A)['invites'].values() if v['email'] == 'ayse@unilever.test'][0]
            check(inv['status'] == 'accepted' and inv['verifiedVia'] == 'code', 'invitation accepted, verified by code')
            C.goto(BASE + '/login?code=' + code + '&email=ayse%40unilever.test')
            C.fill('#up-name', 'X'); C.fill('#up-pw', 'another-pass-123'); C.click('#up button[type=submit]'); C.wait_for_selector('#m:has-text("already exists")')
            check(True, 'the same code cannot create a second account')

            print('12. Removing access takes effect immediately', flush=True)
            A.locator('tr:has-text("ayse@unilever.test") button:has-text("Remove")').click(); A.locator('.modal button:has-text("Remove access")').click(); A.wait_for_timeout(800)
            C.goto(BASE + '/'); C.wait_for_function('() => !document.querySelector(".boot")'); C.wait_for_timeout(800)
            check(C.locator('text=previous access was removed').count() == 1 or C.locator('h1:has-text("Join a workspace")').count() == 1, 'removed member lands on the join screen')
            check('projects' not in state(C), 'removed member receives no project data')

            print('13. Password change, sign out, activity', flush=True)
            B.click('button[aria-label="Change password"]'); B.fill('#pw-cur', CU[1]); B.fill('#pw-next', 'buyer-pass-456'); B.fill('#pw-again', 'buyer-pass-456'); btn(B, 'Change password', exact=True).last.click(); toast(B, 'Password changed')
            B.click('button[aria-label="Sign out"]'); B.wait_for_url(re.compile(r'/login'))
            B.fill('#in-email', CU[0]); B.fill('#in-pw', CU[1]); B.click('#in button[type=submit]'); B.wait_for_selector('#m:has-text("not correct")')
            login(B, (CU[0], 'buyer-pass-456'))
            check(B.locator('.nav-btn:has-text("Unilever")').count() == 1, 'customer signs in with the new password')
            nav(A, '#activity'); A.wait_for_selector('text=Activity log')
            ev = []
            for d in state(A)['audit'].values():
                ev += list((d.get('events') or {}).values())
            acts = [e['act'] for e in ev]
            for a in ['auth.login', 'file.upload', 'summary.generate', 'masterfile.submit', 'influencer.approve', 'masterfile.final_approve', 'assignment.add', 'preview.approve', 'content.submitted', 'perf.public_refresh', 'member.invite_sent', 'member.join', 'auth.password']:
                check(a in acts, 'activity log has ' + a)
            cust_ev = [e for e in ev if e['act'] == 'influencer.approve']
            check(all(e['by'] != '' and e.get('role') == 'customer' for e in cust_ev), 'customer approvals are attributed to the customer by the server')
            nav(B, '#activity'); B.wait_for_selector('text=Activity log')
            t = B.locator('table.tbl').inner_text()
            check('Signed in' not in t and 'Refreshed followers' not in t, 'customer log excludes agency-internal events')
            check('Refreshed public metrics' not in t and 'sha256' not in t and 'container:' not in t, 'customer log shows no public-metrics refresh and no file storage details')
            bev = []
            for d in state(B)['audit'].values():
                bev += list((d.get('events') or {}).values())
            check(any(e['act'] == 'file.upload' for e in bev) and not any(k in (e.get('meta') or {}) for e in bev for k in ('sha256', 'container', 'assetId', 'verified')), 'server strips file storage details from the events the customer receives')
            check('perf.public_refresh' not in [e['act'] for e in bev], 'public-metrics refresh is an agency-only event on the server too')
            check('sha256' in A.locator('table.tbl').inner_text(), 'agency log still shows the file hash')
            print('14. Delete partnership', flush=True)
            nav(A, '#partnerships'); btn(A, 'New partnership').first.click(); A.fill('#np-name', 'Temp Brand'); btn(A, 'Create partnership').click(); A.wait_for_selector('h1:has-text("Temp Brand")')
            A.click('#p-delete'); A.wait_for_selector('.modal:has-text("Delete Temp Brand")')
            A.click('.del-opt:has-text("Delete permanently")')
            check(A.locator('#del-confirm').is_disabled(), 'permanent delete stays disabled until the name is typed')
            A.fill('#del-type', 'Temp Brand'); A.click('#del-confirm'); toast(A, 'Temp Brand deleted permanently')
            st = state(A)
            check(any(v['name'] == 'Temp Brand' and v['status'] == 'purged' for v in st['partnerships'].values()), 'partnership deleted permanently (tombstone kept)')
            check(A.locator('.nav-btn:has-text("Temp Brand")').count() == 0, 'deleted partnership gone from the navigation')
            nav(A, '#partnerships'); A.locator('button[aria-label="Delete Unilever"]').click(); A.wait_for_selector('.modal:has-text("Delete Unilever")')
            A.click('#del-confirm'); toast(A, 'Unilever moved to trash')
            B.wait_for_timeout(1500); B.reload(); B.wait_for_function('() => !document.querySelector(".boot")'); B.wait_for_timeout(800)
            check(B.locator('.nav-btn:has-text("Unilever")').count() == 0, 'customer loses access while the partnership is in the trash')
            nav(A, '#files'); A.click('.tab:has-text("Trash")'); A.locator('tr:has-text("Unilever") button:has-text("Restore")').click(); toast(A, 'Partnership restored')
            B.wait_for_timeout(1500); B.reload(); B.wait_for_function('() => !document.querySelector(".boot")'); B.wait_for_timeout(800)
            check(B.locator('.nav-btn:has-text("Unilever")').count() == 1, 'customer access returns after restore')
            print('14b. Trashed project is hidden from the customer', flush=True)
            def blob_status(page, url):
                return page.request.get(BASE + url).status  # outside the page: no console noise from the expected 404
            st = state(B)
            kids_inf = sorted(k for k, v in st.get('influencers', {}).items() if v.get('projectId') == PRID)
            kids_files = {k: v for k, v in st.get('files', {}).items() if v.get('projectId') == PRID}
            check(len(kids_inf) > 0 and len(kids_files) > 0, 'customer sees Summer Glow creators (%d) and files (%d) before the trash' % (len(kids_inf), len(kids_files)))
            asset = next((v['assetId'] for v in kids_files.values() if v.get('assetId')), None)
            check(asset and blob_status(B, '/_blob/' + asset) == 200, 'customer can open a Summer Glow file before the trash')
            seq0 = api(B, '/api/db/sync?since=0')['body']['seq']
            nav(B, '#j.' + PRID); B.wait_for_selector('h1:has-text("Summer Glow")')
            nav(A, '#j.' + PRID); A.wait_for_selector('h1:has-text("Summer Glow")')
            btn(A, 'Move to trash').first.click(); A.wait_for_selector('.modal:has-text("Move Summer Glow to trash")')
            A.locator('.modal button:has-text("Move to trash")').click(); A.wait_for_selector('h1:has-text("Unilever")')
            B.wait_for_selector('text=Project not found', timeout=10000)
            check('Summer Glow' not in B.locator('.crumbs').inner_text() and B.locator('h1:has-text("Summer Glow")').count() == 0, 'open customer session loses the trashed project live; breadcrumb has no project name')
            shot(B, '14b_customer_trashed_project')
            inc = {d['path']: d for d in api(B, '/api/db/sync?since=%d' % seq0)['body']['docs']}
            check(inc.get('projects/' + PRID, {}).get('deleted') is True and all(inc.get('influencers/' + k, {}).get('deleted') is True for k in kids_inf) and all(inc.get('files/' + k, {}).get('deleted') is True for k in kids_files), 'live sync tells the customer to drop the project, its creators and its files')
            st = state(B)
            check(PRID not in st.get('projects', {}) and not any(v.get('projectId') == PRID for c in ('influencers', 'files') for v in st.get(c, {}).values()), 'full customer sync has no trashed project, creators or files')
            check(api(B, '/api/db/doc?path=projects/' + PRID)['body'].get('exists') is False and api(B, '/api/db/doc?path=influencers/' + kids_inf[0])['body'].get('exists') is False and api(B, '/api/db/doc?path=files/' + list(kids_files)[0])['body'].get('exists') is False, 'direct customer reads of the trashed project, a creator and a file: exists false')
            check(blob_status(B, '/_blob/' + asset) == 404, 'customer cannot download a file of the trashed project')
            ev = [e for d in api(B, '/api/db/list?col=audit')['body']['docs'] for e in d['data'].get('events', {}).values()]
            check(not any(e.get('prid') == PRID for e in ev), 'customer activity log has no lines of the trashed project')
            check(PRID in state(A)['projects'] and state(A)['projects'][PRID]['status'] == 'trashed', 'agency still sees the project in the trash')
            nav(A, '#files'); A.click('.tab:has-text("Trash")'); A.locator('tr:has-text("Summer Glow") button:has-text("Restore")').click(); toast(A, 'Project restored')
            B.wait_for_selector('h1:has-text("Summer Glow")', timeout=10000)
            check('Summer Glow' in B.locator('.crumbs').inner_text(), 'open customer session gets the project back live after restore')
            st = state(B)
            check(sorted(k for k, v in st.get('influencers', {}).items() if v.get('projectId') == PRID) == kids_inf and all(k in st.get('files', {}) for k in kids_files) and blob_status(B, '/_blob/' + asset) == 200, 'after restore the customer sees the same creators and files again')
            print('14c. A trashed file is hidden from the customer (PH-083)', flush=True)
            all_files = state(A)['files']
            names = [v.get('name') for v in all_files.values() if v.get('status') in ('active', 'trashed')]
            fid, f83 = next(((k, v) for k, v in kids_files.items() if v.get('assetId') and v.get('status') == 'active' and names.count(v.get('name')) == 1), (None, None))
            check(fid is not None, 'PH-083: a customer-visible file with a unique name to trash')
            a83 = f83['assetId']
            check(blob_status(B, '/_blob/' + a83) == 200, 'PH-083: customer can download %s before the trash' % f83['name'])
            seq1 = api(B, '/api/db/sync?since=0')['body']['seq']
            nav(A, '#files'); A.click('.tab:has-text("All files")'); A.wait_for_selector('button[aria-label="Move %s to trash"]' % f83['name'])
            A.locator('button[aria-label="Move %s to trash"]' % f83['name']).first.click(); A.wait_for_selector('.modal:has-text("Move to trash?")')
            A.locator('.modal button:has-text("Move to trash")').click(); A.wait_for_selector('.modal:has-text("Move to trash?")', state='detached')
            for _ in range(20):
                if state(A)['files'][fid]['status'] == 'trashed': break
                A.wait_for_timeout(250)
            check(state(A)['files'][fid]['status'] == 'trashed', 'PH-083: agency moved the file to the trash')
            shot(A, '14c_agency_file_trashed')
            inc = {d['path']: d for d in api(B, '/api/db/sync?since=%d' % seq1)['body']['docs']}
            check(inc.get('files/' + fid, {}).get('deleted') is True, 'PH-083: live sync tells the customer to drop the trashed file')
            check(fid not in state(B).get('files', {}), 'PH-083: full customer sync has no trashed file')
            check(api(B, '/api/db/doc?path=files/' + fid)['body'].get('exists') is False, 'PH-083: direct customer read of the trashed file: exists false')
            check(not any(d['path'] == 'files/' + fid for d in api(B, '/api/db/list?col=files')['body']['docs']), 'PH-083: customer file list has no trashed file')
            check(blob_status(B, '/_blob/' + a83) == 404, 'PH-083: customer cannot download the trashed file (404)')
            check(blob_status(A, '/_blob/' + a83) == 200, 'PH-083: agency still opens the trashed file')
            # A live copy of the same bytes in a partnership the customer cannot read does not reopen the link.
            r = api(A, '/api/db/op', {'op': 'set', 'path': 'files/qa83copy', 'data': {'id': 'qa83copy', 'name': 'qa83-copy.bin', 'assetId': a83, 'partnershipId': 'qa83-other', 'status': 'active', 'folder': 'Supporting materials', 'createdAt': '2026-12-27T10:00:00.000Z'}})
            check(r['status'] == 200, 'PH-083: agency adds a live copy outside the customer\'s partnership (got %s)' % r['status'])
            check(blob_status(B, '/_blob/' + a83) == 404, 'PH-083: trashed record + live copy elsewhere is still 404 for the customer')
            r = api(A, '/api/db/op', {'op': 'delete', 'path': 'files/qa83copy'})
            check(r['status'] == 200, 'PH-083: test copy removed')
            nav(A, '#files'); A.click('.tab:has-text("Trash")'); A.locator('tr:has-text("%s") button:has-text("Restore")' % f83['name']).first.click(); toast(A, 'File restored')
            B.wait_for_timeout(1200)
            check(state(B).get('files', {}).get(fid, {}).get('status') == 'active', 'PH-083: after restore the customer sees the file again')
            check(blob_status(B, '/_blob/' + a83) == 200, 'PH-083: after restore the customer downloads the file again (200)')
            nav(A, '#files'); A.click('.tab:has-text("Trash")'); A.wait_for_timeout(400)
            check(A.locator('tr:has-text("%s") button:has-text("Restore")' % f83['name']).count() == 0, 'PH-083: the restored file left the agency trash')
            print('15. Masterfile import and Fetch all', flush=True)
            nav(A, '#p.' + PID + '.projects'); A.wait_for_selector('h1:has-text("Unilever")')
            btn(A, 'New project').first.click(); A.fill('#pj-name', 'Import Test'); A.select_option('#pj-msa', index=1); A.click('.modal .opt:has-text("Vaseline")')
            btn(A, 'Add deliverable').click(); A.click('.modal .pop button:has-text("Creator")')
            btn(A, 'Create project').click(); A.wait_for_selector('h1:has-text("Import Test")')
            btn(A, 'Create Masterfile').click(); A.wait_for_selector('#mf-import')
            A.click('#mf-import'); A.wait_for_selector('.modal:has-text("Import influencers")')
            A.locator('.modal button:has-text("Choose Excel or CSV") + input[type=file]').set_input_files(str(FIX / 'creators.xlsx'))
            A.wait_for_selector('#imp-table')
            check(A.locator('#imp-table .badge:has-text("Ready")').count() == 3, 'import preview: 3 rows ready')
            check(A.locator('#imp-table .badge:has-text("Listed twice")').count() == 1 and A.locator('#imp-table .badge:has-text("No Instagram or TikTok")').count() == 1, 'import preview flags the duplicate and the row without a platform')
            A.evaluate("""() => { window.__maxToasts = 0; new MutationObserver(() => { window.__maxToasts = Math.max(window.__maxToasts, document.querySelectorAll('.toast').length); }).observe(document.body, { childList: true, subtree: true }); }""")
            A.click('#imp-run'); toast(A, '3 creators added to the masterfile', 20000)
            toast(A, 'Stats updated for 4 profiles', 30000)
            mx = A.evaluate('() => window.__maxToasts')
            check(1 <= mx <= 3, 'at most 3 notices on screen at once while importing (%s)' % mx)
            blk = A.evaluate("""() => [...document.querySelectorAll('.toast')].map(t => { const r = t.getBoundingClientRect(); const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!(hit && hit.closest('.toasts')); })""")
            check(blk and not any(blk), 'notices let clicks through to the buttons underneath (%d visible)' % len(blk))
            st = state(A)
            imp = {v['name']: v for v in st['influencers'].values() if v.get('importedFrom') == 'creators.xlsx' and not v.get('removed')}
            check(sorted(imp) == ['Ada Kaya', 'Bora Tan', 'cem.tt'], 'imported creators: %s' % sorted(imp))
            ada = imp['Ada Kaya']['platforms']['instagram']
            check(ada['followers'] == 12500 and ada['er'] == 4.2 and ada['fetched']['followers'] == 48200, 'numbers from the file (Turkish 12,5B) kept; fetched values stored next to them')
            check(imp['Bora Tan']['tier'] == 'nano' and imp['Bora Tan']['platforms']['tiktok']['followers'] == 23400, 'type from the file kept; missing numbers fetched')
            check(imp['cem.tt']['tier'] == 'micro' and imp['cem.tt']['platforms']['tiktok']['handle'] == 'cem.tt', 'name from handle; type set from fetched followers')
            check(any(v['folder'] == 'Masterfile Imports' and v['verified'] for v in st['files'].values()), 'imported file stored and verified in Masterfile Imports')
            # The raw import file is agency-internal: the brand never receives, reads or downloads it (PH-012).
            IMPF = [k for k, v in st['files'].items() if v['folder'] == 'Masterfile Imports' and v.get('status') == 'active'][0]
            IMPA = st['files'][IMPF]['assetId']
            r = api(A, '/api/db/op', {'op': 'set', 'path': 'filetext/' + IMPF, 'data': {'fileId': IMPF, 'partnershipId': PID, 'text': 'name,fee', 'createdAt': '2026-10-21T10:00:00.000Z'}})
            check(r['status'] == 200, 'agency can index text for the import file')
            blob = lambda pg: pg.context.request.get(BASE + '/_blob/' + IMPA).status
            check(blob(A) == 200, 'agency still downloads the import file')
            sb = state(B)
            check(IMPF not in sb.get('files', {}), 'brand sync carries no Masterfile Imports file')
            check(api(B, '/api/db/doc?path=files/' + IMPF)['body']['exists'] is False and api(B, '/api/db/doc?path=filetext/' + IMPF)['body']['exists'] is False, 'brand direct read of the import file and its text: exists false')
            bl = api(B, '/api/db/list?col=files')
            check(bl['status'] == 200 and not any(d['path'] == 'files/' + IMPF for d in bl['body']['docs']), 'brand file listing has no import file')
            check(blob(B) == 404, 'brand download of the import file: 404')
            bev = [e for d in sb.get('audit', {}).values() for e in (d.get('events') or {}).values()]
            check(not any((e.get('meta') or {}).get('folder') == 'Masterfile Imports' for e in bev) and not any(e.get('ref') == IMPF for e in bev), 'brand activity log has no import file event')
            nav(B, '#files'); B.wait_for_selector('h1:has-text("Files")'); B.wait_for_timeout(500)
            check(B.locator('text=creators.xlsx').count() == 0 and B.locator('option:has-text("Masterfile Imports")').count() == 0, 'brand Files & storage: no Masterfile Imports folder or file')
            nav(B, '#p.' + PID + '.files'); B.wait_for_selector('.folder-nav'); B.wait_for_timeout(300)
            check(B.locator('text=creators.xlsx').count() == 0, 'brand partnership Files tab: no import file')
            shot(B, 'h15b_brand_files_no_import')
            nav(A, '#files'); A.wait_for_selector('h1:has-text("Files")'); A.wait_for_timeout(400)
            check(A.locator('#files-q').count() == 1 and A.locator('tr:has-text("creators.xlsx")').count() >= 1, 'agency Files & storage still lists the import file')
            # Failed uploads are the agency's to retry: the brand never receives the file record or its log line (PH-071).
            big = OUT / 'buyuk_video_taslak.pdf'; big.write_bytes(b'%PDF-1.4\n' + b'0' * (21 * 1024 * 1024))
            nav(A, '#p.' + PID + '.overview'); A.wait_for_selector('h1:has-text("Unilever")')
            fin(A, 'Add supporting materials').set_input_files(str(big))
            for _ in range(60):
                st = state(A)
                if any(v.get('name') == 'buyuk_video_taslak.pdf' and v.get('status') == 'failed' for v in st.get('files', {}).values()): break
                A.wait_for_timeout(500)
            check(A.locator('text=over 20 MB').count() >= 1, 'agency sees why the upload failed (over 20 MB)')
            big.unlink()
            FAILF = [k for k, v in st['files'].items() if v.get('name') == 'buyuk_video_taslak.pdf']
            check(len(FAILF) == 1 and st['files'][FAILF[0]]['status'] == 'failed', 'agency keeps the failed upload record (status failed)')
            for _ in range(30):
                aev = [e for d in state(A).get('audit', {}).values() for e in (d.get('events') or {}).values() if e.get('act') == 'file.upload_failed' and e.get('ref') in FAILF]
                if aev: break
                A.wait_for_timeout(500)
            check(len(aev) == 1 and aev[0].get('scope') == 'agency', 'failed upload is logged once, agency-scoped (%s)' % [(e.get('scope'), e.get('text', '')[:40]) for e in aev])
            sb = state(B)
            check(not any(v.get('status') in ('failed', 'uploading') for v in sb.get('files', {}).values()) and FAILF[0] not in sb.get('files', {}), 'brand sync carries no failed or unfinished upload')
            check(api(B, '/api/db/doc?path=files/' + FAILF[0])['body']['exists'] is False, 'brand direct read of the failed upload: exists false')
            bl = api(B, '/api/db/list?col=files')
            check(bl['status'] == 200 and not any(d['path'] == 'files/' + FAILF[0] for d in bl['body']['docs']), 'brand file listing has no failed upload')
            bev = [e for d in sb.get('audit', {}).values() for e in (d.get('events') or {}).values()]
            check(not any(e.get('act') == 'file.upload_failed' for e in bev) and not any(e.get('ref') == FAILF[0] for e in bev), 'brand activity log has no upload failed line')
            # Older unscoped failure events (written before this fix) are filtered on the server too.
            day = sorted(d for d in st.get('audit', {}))[-1]
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'audit/' + day, 'data': {'events': {'legacyfail1': {'id': 'legacyfail1', 'at': '2026-12-10T06:04:00.000Z', 'by': None, 'act': 'file.upload_failed', 'pid': PID, 'ref': FAILF[0], 'refName': 'empty.pdf', 'text': 'Upload failed: empty.pdf'}}}})
            check(r['status'] == 200 and not any(e.get('act') == 'file.upload_failed' for d in state(B).get('audit', {}).values() for e in (d.get('events') or {}).values()), 'an unscoped upload failed event still never reaches the brand')
            nav(B, '#p.' + PID + '.files'); B.wait_for_selector('.folder-nav'); B.wait_for_timeout(400)
            check(B.locator('text=buyuk_video_taslak.pdf').count() == 0 and B.locator('text=Upload failed').count() == 0, 'brand partnership Files tab: no failed upload')
            nav(B, '#p.' + PID + '.activity'); B.wait_for_timeout(500)
            check(B.locator('text=Upload failed').count() == 0, 'brand activity: no upload failed line')
            shot(B, 'h15x_brand_no_failed_upload')
            nav(A, '#p.' + PID + '.files'); A.wait_for_selector('.folder-nav'); A.wait_for_timeout(400)
            check(A.locator('tr:has-text("buyuk_video_taslak.pdf") >> text=Upload failed').count() >= 1, 'agency partnership Files still shows the failed upload')
            shot(A, 'h15y_agency_failed_upload')
            nav(A, '#j.' + [k for k, v in st['projects'].items() if v['name'] == 'Import Test'][0] + '.masterfile'); A.wait_for_selector('#mf-refresh')
            A.click('#mf-refresh'); toast(A, 'Stats updated for 4 profiles', 30000)
            check(True, 'Fetch all runs through every creator in the masterfile')
            # ER range: the import preview does not mark out-of-range ER as ready; the server refuses it.
            A.click('#mf-import'); A.wait_for_selector('.modal:has-text("Import influencers")')
            A.locator('.modal button:has-text("Choose Excel or CSV") + input[type=file]').set_input_files(str(FIX / 'creators_er.xlsx'))
            A.wait_for_selector('#imp-table')
            check(A.locator('#imp-table tr:has-text("Er Ondalik") .badge:has-text("Ready")').count() == 1 and '4.38%' in A.locator('#imp-table tr:has-text("Er Ondalik")').inner_text() and '4375' not in A.locator('#imp-table tr:has-text("Er Ondalik")').inner_text(), "import preview: ER '4,375' row ready, not read as 4375")
            check(A.locator('#imp-table tr:has-text("Er Buyuk") .badge:has-text("between 0 and 100")').count() == 1 and A.locator('#imp-table tr:has-text("Er Eksi") .badge:has-text("between 0 and 100")').count() == 1, 'import preview: ER 150 and -2 rows not ready (ER must be between 0 and 100)')
            A.keyboard.press('Escape'); A.wait_for_timeout(300)
            if A.locator('.modal:has-text("Import influencers")').count(): A.locator('.modal button:has-text("Cancel")').first.click()
            ada_id = [k for k, v in st['influencers'].items() if v['name'] == 'Ada Kaya'][0]
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ada_id, 'data': {'platforms': {'instagram': {'er': 150}}}})
            check(r['status'] == 400, 'server refuses ER 150 (got %s)' % r['status'])
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ada_id, 'data': {'platforms': {'instagram': {'er': -2}}}})
            check(r['status'] == 400, 'server refuses ER -2 (got %s)' % r['status'])
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ada_id, 'data': {'platforms': {'instagram': {'er': 4.375}}}})
            check(r['status'] == 200 and state(A)['influencers'][ada_id]['platforms']['instagram']['er'] == 4.375, 'server accepts ER 4.375')
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ada_id, 'data': {'platforms': {'instagram': {'er': 4.2}}}})
            check(r['status'] == 200, 'ER restored to the value from the file')
            A.wait_for_selector('tr:has-text("Bora Tan") .tier-clash')
            check(A.locator('tr:has-text("Bora Tan") .tier-clash').count() == 1 and A.locator('tr:has-text("Ada Kaya") .tier-clash').count() == 0, 'fetched 23.4K followers on a "nano" row bring up the type warning by themselves')
            # Same Instagram account typed again as a profile link: refused, row count unchanged.
            n_rows = A.locator('tr[id^="inf-row-"]').count()
            btn(A, 'Add influencer').click(); A.fill('#inf-name', 'Ada K.'); A.click('.modal .opt:has-text("Instagram")')
            A.fill('#inf-h-instagram', 'https://www.instagram.com/Ada.Kaya/'); A.fill('#inf-f-instagram', '12500')
            btn(A, 'Add to masterfile').click(); A.wait_for_selector('#inf-dup')
            check('Ada Kaya' in A.locator('#inf-dup').inner_text(), 'adding the same account again says it is already in the masterfile: %s' % A.locator('#inf-dup').inner_text())
            A.locator('#inf-dup button').click(); A.wait_for_selector('.modal', state='detached')
            A.wait_for_timeout(500)
            st = state(A)
            check(A.locator('tr[id^="inf-row-"]').count() == n_rows and len([v for v in st['influencers'].values() if v.get('projectId') == [k for k, x in st['projects'].items() if x['name'] == 'Import Test'][0] and not v.get('removed')]) == n_rows, 'duplicate not stored, row count unchanged (%d)' % n_rows)
            # Second list: a 34.9K "nano" row is imported with a warning; an existing account in another letter case is skipped.
            A.click('#mf-import'); A.wait_for_selector('.modal:has-text("Import influencers")')
            A.locator('.modal button:has-text("Choose Excel or CSV") + input[type=file]').set_input_files(str(FIX / 'creators_tier.xlsx'))
            A.wait_for_selector('#imp-table')
            check(A.locator('#imp-table tr:has-text("Deniz Nano") .tier-clash').count() == 1, 'import preview: 34.9K followers typed "nano" gets the type warning')
            check(A.locator('#imp-table tr:has-text("Ada K.") .badge:has-text("Already in this masterfile")').count() == 1, 'import skips an account already in the masterfile (case and link form ignored)')
            if A.locator('#imp-fetch').count(): A.uncheck('#imp-fetch')
            A.click('#imp-run'); toast(A, '1 creator added to the masterfile', 20000)
            A.wait_for_selector('tr:has-text("Deniz Nano") .tier-clash')
            st = state(A)
            dn = [(k, v) for k, v in st['influencers'].items() if v['name'] == 'Deniz Nano'][0]
            check(dn[1]['tier'] == 'nano' and dn[1]['platforms']['instagram']['followers'] == 34900, 'the type in the file is kept (agency decision), warning shown on the masterfile row')
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/' + dn[0], 'data': {'state': 'pending'}})
            nav(B, '#j.' + [k for k, x in st['projects'].items() if x['name'] == 'Import Test'][0] + '.masterfile'); B.wait_for_selector('text=Deniz Nano')
            check(B.locator('.tier-clash').count() == 0 and B.locator('text=Type doesn\'t match').count() == 0, 'the brand does not see the type warning')
            # PH-032: creators the agency never sent stay agency-internal on the server, not only in the UI.
            IPRX = [k for k, x in st['projects'].items() if x['name'] == 'Import Test'][0]
            drafts32 = {k: v['name'] for k, v in state(A)['influencers'].items() if v.get('projectId') == IPRX and v.get('state') == 'draft' and not v.get('removed')}
            sb32 = state(B)
            bnames = sorted(v['name'] for v in sb32['influencers'].values() if v.get('projectId') == IPRX)
            check(len(drafts32) == 3 and not any(k in sb32['influencers'] for k in drafts32) and bnames == ['Deniz Nano'], 'PH-032: brand sync carries no unsent draft creator (brand gets %s)' % bnames)
            d32 = list(drafts32)[0]
            check(api(B, '/api/db/doc?path=influencers/' + d32)['body']['exists'] is False, 'PH-032: brand direct read of a draft creator: exists false')
            bl32 = api(B, '/api/db/list?col=influencers')
            check(bl32['status'] == 200 and not any(d['path'] == 'influencers/' + k for d in bl32['body']['docs'] for k in drafts32), 'PH-032: brand creator listing has no draft creator')
            check(api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/' + d32, 'data': {'state': 'approved'}})['status'] == 403, 'PH-032: brand cannot approve a draft it cannot see')
            B.wait_for_selector('#mf-count'); B.wait_for_timeout(300)
            mfc = B.locator('#mf-count').inner_text(); nrow = B.locator('#mf-table tr[id^="inf-row-"]').count()
            check(mfc.startswith('%d creator' % nrow) and nrow == 1 and 'not sent' not in mfc, 'PH-032: brand masterfile count matches the table (%s, %d rows)' % (mfc, nrow))
            tb32 = B.locator('#mf-count').evaluate("e => [...e.closest('.stack').querySelectorAll('.badge')].slice(1).map(b => b.textContent)")
            listed32 = sum(int(re.match(r'\S+ (\d+)', t).group(1)) for t in tb32 if re.match(r'\S+ \d+', t))
            check(listed32 == nrow, 'PH-032: brand scope counter counts only the creators it sees (%s)' % tb32)
            check(A.locator('#mf-count:has-text("not sent")').count() == 1, 'PH-032: the agency still sees "· N not sent": %s' % A.locator('#mf-count').inner_text())
            # Removed creators: hidden unless one of their pieces is live (results keep counting, PH-022).
            r1 = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/ph32rm', 'data': {'name': 'Gone Creator', 'partnershipId': PID, 'projectId': IPRX, 'state': 'approved', 'removed': True, 'order': 90, 'tier': 'nano', 'platforms': {'instagram': {'enabled': True, 'handle': 'gone.creator', 'followers': 5000, 'er': 3}}, 'assignments': {}, 'createdAt': '2026-11-03T10:00:00.000Z'}})
            r2 = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/ph32live', 'data': {'name': 'Gone Live', 'partnershipId': PID, 'projectId': IPRX, 'state': 'approved', 'removed': True, 'order': 91, 'tier': 'nano', 'platforms': {'instagram': {'enabled': True, 'handle': 'gone.live', 'followers': 5000, 'er': 3}}, 'assignments': {'gl1': {'platform': 'instagram', 'type': 'reels', 'publish': {'status': 'live', 'url': 'https://www.instagram.com/reel/ph32live/', 'at': '2026-11-01'}, 'createdAt': '2026-11-01T10:00:00.000Z'}}, 'createdAt': '2026-11-03T10:00:00.000Z'}})
            sb32 = state(B)
            check(r1['status'] == 200 and r2['status'] == 200 and 'ph32rm' not in sb32['influencers'] and 'ph32live' in sb32['influencers'], 'PH-032: removed creator without live content hidden from the brand; with a live piece it stays for results')
            api(A, '/api/db/op', {'op': 'delete', 'path': 'influencers/ph32rm'}); api(A, '/api/db/op', {'op': 'delete', 'path': 'influencers/ph32live'})
            btn(A, re.compile('Submit for review')).click(); toast(A, 'Masterfile submitted')
            check(True, 'Submit for review clicks straight away while notices are showing')
            A.wait_for_timeout(400)
            sb32 = state(B)
            check(all(k in sb32['influencers'] for k in drafts32), 'PH-032: after Submit for review the brand receives the creators')
            B.wait_for_selector('#mf-table tr:has-text("Bora Tan")')
            check(True, 'PH-032: brand masterfile shows the sent creators live (sync nudge)')
            shot(A, 'h15_import')
            IPR0 = [k for k, v in state(A)['projects'].items() if v['name'] == 'Import Test'][0]
            B.set_viewport_size({'width': 390, 'height': 844})
            nav(B, '#j.' + IPR0 + '.masterfile'); B.wait_for_selector('#mf-table tr:has-text("Bora Tan") button:has-text("Approve")')
            ab_ = B.locator('#mf-table tr:has-text("Bora Tan") button:has-text("Approve")').bounding_box()
            st_ = B.locator('#mf-table tr:has-text("Bora Tan") .badge').first.bounding_box()
            sw = B.evaluate('() => document.documentElement.scrollWidth')
            check(ab_['x'] >= 0 and ab_['x'] + ab_['width'] <= 390 and st_['x'] + st_['width'] <= 390 and sw <= 390, 'phone 390 px: Status and Approve visible without sideways scrolling (page width %s)' % sw)
            shot(B, 'h15b_phone_masterfile')
            B.locator('#mf-table tr:has-text("Bora Tan") button:has-text("Approve")').click(); toast(B, 'Bora Tan approved')
            nav(B, '#j.' + PRID + '.masterfile'); B.wait_for_selector('#deliv-table')
            B.locator('#deliv-table tbody tr').last.hover()
            check(B.evaluate("() => [...document.querySelectorAll('#deliv-table td.ph-hide')].filter(td => td.offsetParent).length") == 0, 'phone 390 px: empty deliverable cells stay hidden, also under the pointer')
            over = B.evaluate("""() => [...document.querySelectorAll('#deliv-table td')].filter(td => td.offsetParent && td.getBoundingClientRect().right > 391).length""")
            check(over == 0 and B.evaluate('() => document.documentElement.scrollWidth') <= 390, 'phone 390 px: every Remaining deliverables value is on screen (%s cut)' % over)
            shot(B, 'h15c_phone_deliverables')
            nav(B, '#j.' + PRID + '.review'); B.wait_for_selector('#review-table')
            over = B.evaluate("""() => [...document.querySelectorAll('#review-table td')].filter(td => td.offsetParent && td.getBoundingClientRect().right > 391).length""")
            check(over == 0, 'phone 390 px: content review rows fit the screen (%s cut)' % over)
            shot(B, 'h15d_phone_review')
            B.set_viewport_size({'width': 1360, 'height': 900})
            print('16. Admin and member access (agency and brand)', flush=True)
            IPR = [k for k, v in st['projects'].items() if v['name'] == 'Import Test'][0]
            # The same creator (same Instagram handle) approved in a second project: the dashboard lists both projects.
            r = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/elifsecond', 'data': {'name': 'Elif Y.', 'partnershipId': PID, 'projectId': IPR, 'state': 'approved', 'order': 9, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': 'elif.yilmaz', 'followers': 48200, 'er': 5.1}}, 'createdAt': '2026-10-14T12:00:00.000Z'}})
            check(r['status'] == 200, 'second-project row for the same creator stored')
            nav(A, '#d.all'); A.wait_for_selector('#dash-creators tr:has-text("Elif") .dash-proj:has-text("Import Test")')
            cell = A.locator('#dash-creators tr:has-text("Elif") .dash-proj').inner_text()
            check('Summer Glow' in cell and 'Import Test' in cell and A.locator('#dash-creators tr:has-text("Elif")').count() == 1, 'dashboard Projects column: one row for the creator, both projects listed (%s)' % cell.replace('\n', ' '))
            nav(A, '#d.j-' + PRID); A.wait_for_selector('button:has-text("Open project")')
            check(A.locator('#dash-creators tr:has-text("Elif") .dash-proj .tag.out:has-text("Import Test")').count() == 1, 'project dashboard shows the other project dimmed')
            A.locator('#dash-creators tr:has-text("Elif") .dash-proj .tag:has-text("Import Test")').click(); A.wait_for_function('() => location.hash === "#d.j-' + IPR + '"')
            check(True, 'clicking a project tag opens that project\'s dashboard')
            shot(A, 'h16a_dashboard_projects')
            nav(A, '#d.all'); A.wait_for_selector('#dash-creators button.lnk:has-text("Elif")')
            A.locator('#dash-creators button.lnk:has-text("Elif")').click(); A.wait_for_selector('#creator-dash')
            check(A.locator('#creator-campaigns tbody tr:has-text("Summer Glow")').count() == 1 and A.locator('#creator-campaigns tbody tr:has-text("Import Test")').count() == 1 and A.locator('#creator-campaigns tr.tot').count() == 1, 'influencer dashboard: both campaigns plus a consolidated row')
            check(A.locator('#creator-content img.thumb').count() >= 1 and A.locator('#creator-content a:has-text("View post")').count() >= 1, 'influencer dashboard lists what they posted with link and screenshot')
            check(A.locator('#creator-dash .kpi:has-text("Campaigns") .v').inner_text() == '2', 'influencer dashboard counts 2 campaigns')
            shot(A, 'h16b_influencer_dashboard')
            EID = [k for k, v in state(B)['influencers'].items() if v['name'] == 'Elif Yilmaz'][0]
            nav(B, '#d.i-' + EID); B.wait_for_selector('#creator-dash')
            check(B.locator('#creator-campaigns tbody tr:has-text("Summer Glow")').count() == 1 and B.locator('.mini-tag').count() == 0, 'brand user opens the same influencer dashboard for their campaigns')
            ADA = [k for k, v in st['influencers'].items() if v['name'] == 'Ada Kaya' and not v.get('removed')][0]
            nav(A, '#team'); A.wait_for_selector('text=Agency team')
            btn(A, 'Invite members').click(); A.fill('#inv-emails', 'mira@gamesmedya.test')
            check(A.locator('input[name=inv-role][value=edit]').is_checked(), 'invitations default to Member with Edit access')
            A.check('input[name=inv-role][value=view]'); btn(A, re.compile('Create 1 invitation')).click()
            A.wait_for_selector('.codebox'); mcode = A.locator('.modal .codebox').inner_text(); btn(A, 'Done').click()
            D_ctx, D = new_ctx('member')
            D.goto(BASE + '/login?code=' + mcode + '&email=mira%40gamesmedya.test')
            D.fill('#up-name', 'Mira Member'); D.fill('#up-pw', 'mira-pass-12345'); D.click('#up button[type=submit]')
            D.wait_for_function('() => location.pathname === "/" && !document.querySelector(".boot")', timeout=15000); D.wait_for_timeout(900)
            check(D.locator('#view-only').count() == 1, 'agency member with View access sees the View only badge')
            check(D.locator('.nav-btn:has-text("Finance")').count() == 0 and D.locator('.nav-btn:has-text("Team")').count() == 0 and D.locator('.nav-btn:has-text("Settings")').count() == 0, 'member sees no Finance, Team or Settings')
            check(btn(D, 'New partnership').count() == 0, 'view member cannot create partnerships')
            nav(D, '#j.' + IPR + '.masterfile'); D.wait_for_selector('text=Ada Kaya')
            check(D.locator('#mf-import').count() == 0 and btn(D, 'Add influencer').count() == 0, 'view member gets no edit controls on the masterfile')
            sd = state(D)
            check('finance' not in sd, 'member sync contains no finance')
            check(IMPF in sd.get('files', {}) and blob(D) == 200, 'agency member sees and downloads the import file')
            check(api(D, '/api/db/doc?path=finance/' + PID)['body']['exists'] is False, 'direct finance read refused for a member')
            ab = ((state(A)['partnerships'][PID].get('summary') or {}).get('data') or {}).get('budget')
            mb = ((sd['partnerships'][PID].get('summary') or {}).get('data') or {}).get('budget')
            check(bool(ab) and not mb, 'brief budget line visible to the owner, withheld from members')
            r = api(D, '/api/db/op', {'op': 'update', 'path': 'projects/' + IPR, 'data': {'name': 'Changed by viewer'}})
            check(r['status'] == 403, 'server refuses writes from a View member (%s)' % r['status'])
            nav(A, '#team'); A.wait_for_selector('text=Agency team')
            A.select_option('select[aria-label="Access for mira@gamesmedya.test"]', 'edit'); toast(A, 'Access set to Edit')
            D.wait_for_selector('#mf-import', timeout=12000)
            check(D.locator('#view-only').count() == 0, 'switch to Edit reaches the member live')
            r = api(D, '/api/db/op', {'op': 'update', 'path': 'projects/' + IPR, 'data': {'updatedAt': '2026-10-14T12:00:00.000Z'}})
            check(r['status'] == 200, 'member with Edit can change projects (%s)' % r['status'])
            check(D.locator('.nav-btn:has-text("Finance")').count() == 0 and api(D, '/api/db/doc?path=finance/' + PID)['body']['exists'] is False, 'member with Edit still has no finance')
            r = api(D, '/api/db/op', {'op': 'update', 'path': 'settings/workspace', 'data': {'agencyName': 'X'}})
            check(r['status'] == 403, 'member cannot change workspace settings')
            A.select_option('select[aria-label="Role for mira@gamesmedya.test"]', 'admin'); toast(A, 'Role updated')
            D.wait_for_selector('.nav-btn:has-text("Finance")', timeout=12000)
            check(api(D, '/api/db/doc?path=finance/' + PID)['body']['exists'] is True and D.locator('.nav-btn:has-text("Team")').count() == 1, 'promoted to Admin: finance and team appear')
            check(A.locator('tr:has-text("mira@gamesmedya.test") select[aria-label^="Access for"]').count() == 0, 'admins have full access (no Edit/View switch)')
            shot(A, 'h16_team')
            nav(B, '#p.' + PID + '.members'); B.wait_for_selector('text=Customer members')
            btn(B, 'Invite members').click(); B.fill('#inv-emails', 'emre@unilever.test'); B.check('input[name=inv-role][value=view]'); btn(B, re.compile('Create 1 invitation')).click()
            B.wait_for_selector('.codebox'); ecode = B.locator('.modal .codebox').inner_text(); btn(B, 'Done').click()
            E_ctx, E = new_ctx('brand-member')
            E.goto(BASE + '/login?code=' + ecode + '&email=emre%40unilever.test')
            E.fill('#up-name', 'Emre Brand'); E.fill('#up-pw', 'emre-pass-12345'); E.click('#up button[type=submit]')
            E.wait_for_function('() => location.pathname === "/" && !document.querySelector(".boot")', timeout=15000); E.wait_for_timeout(900)
            nav(E, '#p.' + PID + '.members'); E.wait_for_selector('text=Customer members')
            check(E.locator('.badge:has-text("Member · View")').count() == 1 and btn(E, 'Invite members').count() == 0, 'brand member with View: badge shown, cannot invite')
            uid = api(E, '/api/me')['body']['id']
            r = api(E, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ADA, 'data': {'comments': {'cview1': {'text': 'Looks good', 'by': uid, 'at': '2026-10-14T12:00:00.000Z'}}}})
            check(r['status'] == 403, 'brand member with View cannot comment or approve (%s)' % r['status'])
            nav(E, '#j.' + PRID + '.review'); E.wait_for_selector('#review-table')
            check(E.locator('.view-only-note:has-text("view-only access")').count() == 1 and E.locator('#review-table button:has-text("Approve"), #review-table button:has-text("Comment")').count() == 0, 'PH-016: brand View member sees the view-only note on Content review, no Approve/Comment buttons')
            shot(E, 'h16b_brand_view_review')
            nav(E, '#j.' + PRID + '.submission'); E.wait_for_selector('text=approved pieces are posted')
            check(E.locator('.view-only-note').count() == 1, 'PH-016: the same note on Content submission')
            nav(E, '#p.' + PID + '.members'); E.wait_for_selector('text=Customer members')
            B.select_option('select[aria-label="Access for emre@unilever.test"]', 'edit'); toast(B, 'Access set to Edit')
            E.wait_for_selector('.badge:has-text("Member · Edit")', timeout=12000)
            r = api(E, '/api/db/op', {'op': 'update', 'path': 'influencers/' + ADA, 'data': {'comments': {'cedit1': {'text': 'Looks good', 'by': uid, 'at': '2026-10-14T12:00:00.000Z'}}}})
            check(r['status'] == 200, 'after the switch to Edit the brand member can comment (%s)' % r['status'])
            nav(E, '#j.' + PRID + '.review'); E.wait_for_selector('#review-table')
            check(E.locator('.view-only-note').count() == 0, 'PH-016: no view-only note once the member has Edit')
            check('finance' not in state(E), 'brand members never receive finance')
            h = api(A, '/api/health')['body']
            check(h['ok'] and h['errors24h'] == 0 and h['storage']['files'] >= 6, 'health endpoint: no server errors, %s files stored' % h['storage']['files'])
            LONG = 'Yaz Işıltısı — Güneş Koruyucu Şampuan Lansmanı ve Çok Uzun Türkçe Kampanya Adı'
            check(api(A, '/api/db/op', {'op': 'update', 'path': 'projects/' + PRID, 'data': {'name': LONG}})['status'] == 200, 'project renamed to a %d-character Turkish name for the phone check' % len(LONG))
            A.set_viewport_size({'width': 390, 'height': 844}); B.set_viewport_size({'width': 390, 'height': 844})
            wide = []
            for h in ['#j.' + PRID + '.masterfile', '#j.' + PRID + '.match', '#j.' + PRID + '.performance', '#p.' + PID + '.overview', '#partnerships', '#dashboards', '#d.p-' + PID, '#d.j-' + PRID, '#d.i-' + EID, '#home', '#activity', '#files', '#team', '#finance', '#settings']:
                nav(A, h); A.wait_for_timeout(400); w_ = A.evaluate('() => document.documentElement.scrollWidth')
                if w_ > 392: wide.append((h, w_))
            check(not wide, 'no horizontal scroll at phone width on any page %s' % wide)
            nav(A, '#d.j-' + PRID); A.wait_for_selector('#dash-scope')
            r_ = A.evaluate('() => { const e = document.querySelector("#dash-scope"), b = e.getBoundingClientRect(); return { right: b.right, title: e.title, ov: getComputedStyle(e).textOverflow }; }')
            check(r_['right'] <= 390 and r_['title'] == LONG and r_['ov'] == 'ellipsis', 'phone: dashboard scope picker fits the screen and shortens the long name (right %d px)' % r_['right'])
            tags = A.evaluate('() => [...document.querySelectorAll("#dash-creators .dash-proj .tag")].map(t => ({ w: t.getBoundingClientRect().width, sw: t.scrollWidth, cw: t.clientWidth, title: t.title }))')
            check(tags and all(t['w'] <= 200.5 for t in tags) and any(t['sw'] > t['cw'] and LONG in t['title'] for t in tags), 'phone: Projects tags stay within 200 px and the long name is shortened with its full name on hover')
            shot(A, 'h13b_dash_mobile_long_name')
            wideB = []
            for h in ['#dashboards', '#d.p-' + PID, '#d.j-' + PRID]:
                nav(B, h); B.wait_for_timeout(400); w_ = B.evaluate('() => document.documentElement.scrollWidth')
                if w_ > 392: wideB.append((h, w_))
            check(not wideB, 'brand at phone width: dashboards with a long project name do not scroll sideways %s' % wideB)
            shot(B, 'h13c_brand_dash_mobile')
            shot(A, 'h13_mobile')

            print('17. Scope edits keep assigned work in sight (PH-015, PH-014)', flush=True)
            A.set_viewport_size({'width': 1360, 'height': 900}); B.set_viewport_size({'width': 1360, 'height': 900})
            sp = state(A)['projects'][PRID]
            def scope_project(pid_, name, content, reels):
                # reels: list of (review, live, perf) per assigned Instagram Reels; the TikTok Post is done with data.
                at = '2026-10-20T10:00:00.000Z'
                r1 = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/' + pid_, 'data': {'name': name, 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': content, 'creators': [], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 1, 'approvedAt': at}, 'createdAt': at}})
                asg = {'t0': {'platform': 'tiktok', 'type': 'post', 'createdAt': at, 'review': {'status': 'approved'}, 'publish': {'status': 'live'}, 'perf': {'views': 900, 'likes': 40}}}
                for n, (rv, live, perf) in enumerate(reels):
                    a = {'platform': 'instagram', 'type': 'reels', 'createdAt': '2026-10-2%dT10:00:00.000Z' % n}
                    if rv: a['review'] = {'status': rv}
                    if live: a['publish'] = {'status': 'live'}
                    if perf: a['perf'] = {'views': 1000, 'likes': 50}
                    asg['r%d' % n] = a
                r2 = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/' + pid_ + 'i', 'data': {'name': 'Scope Creator', 'partnershipId': PID, 'projectId': pid_, 'state': 'approved', 'order': 1, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': 'scope.creator', 'followers': 20000, 'er': 4}}, 'assignments': asg, 'createdAt': at}})
                return r1['status'] == 200 and r2['status'] == 200
            IG4 = [{'platform': 'instagram', 'type': 'reels', 'qty': 4}, {'platform': 'tiktok', 'type': 'post', 'qty': 1}]
            check(scope_project('scopea', 'Scope Lock', IG4, [('approved', True, True)] + [(None, False, False)] * 5), 'project with 6 assigned Reels, one already live')
            nav(A, '#j.scopea'); A.wait_for_selector('h1:has-text("Scope Lock")')
            btn(A, 'Edit scope').click(); A.wait_for_selector('.modal')
            A.locator('.modal .sub-card .between:has-text("Instagram") button:has-text("Remove platform")').click()
            btn(A, 'Save changes').click(); A.wait_for_selector('#scope-impact.crit')
            imp = A.locator('#scope-impact').inner_text()
            check('Instagram Reels' in imp and '6 pieces assigned' in imp and '1 live' in imp and 'cannot be removed' in imp, 'removing Instagram with 6 assigned Reels (1 live) is blocked with the counts: %s' % imp.replace('\n', ' ')[:160])
            check([c['type'] for c in state(A)['projects']['scopea']['content']] == ['reels', 'post'], 'blocked removal leaves the project scope unchanged on the server')
            shot(A, 'h17a_scope_blocked')
            btn(A, 'Cancel').click(); A.wait_for_selector('.modal', state='detached')
            btn(A, 'Edit scope').click(); A.wait_for_selector('.modal')
            A.locator('.modal .sub-card input[inputmode="numeric"]').first.fill('2')
            btn(A, 'Save changes').click(); A.wait_for_selector('#scope-impact.warn')
            imp = A.locator('#scope-impact').inner_text()
            check('target 4 → 2' in imp and '4 will count as outside scope' in imp and btn(A, 'Confirm and save').count() == 1, 'lowering Reels 4 → 2 below 6 assigned warns first: %s' % imp.replace('\n', ' ')[:160])
            check(state(A)['projects']['scopea']['content'][0]['qty'] == 4, 'nothing saved before the confirmation')
            btn(A, 'Confirm and save').click(); toast(A, 'Project updated')
            check(state(A)['projects']['scopea']['content'][0]['qty'] == 2, 'confirmed: Reels target saved as 2')
            A.wait_for_selector('#outside-line')
            check('4 pieces outside scope' in A.locator('#outside-line').inner_text(), 'progress card counts the 4 Reels outside scope')
            # Instagram already gone from the scope while 6 Reels are assigned and posted (data written before this fix): never 100%.
            check(scope_project('scopeb', 'Scope Gone', [{'platform': 'tiktok', 'type': 'post', 'qty': 1}], [('approved', True, True)] + [('approved', False, False)] * 5), 'project whose scope no longer has Instagram but 6 Reels are assigned')
            for pg, who in ((A, 'agency'), (B, 'brand')):
                pg.wait_for_timeout(600); nav(pg, '#j.scopeb'); pg.wait_for_selector('#stage-line')
                big = pg.locator('.tr-big').inner_text().replace('\n', ''); line = pg.locator('#stage-line').inner_text(); out = pg.locator('#outside-line').inner_text()
                check(big != '100%' and 'All five stages complete' not in line and 'outside scope' in line and '6 pieces outside scope' in out, '%s: work outside the scope keeps the card below 100%% (%s · %s · %s)' % (who, big, line, out))
            shot(B, 'h17b_brand_outside_scope')
            # Removing a type whose pieces are all unsent: confirm, and the unsent pieces go with it.
            check(scope_project('scopec', 'Scope Unsent', IG4, [(None, False, False)] * 6), 'project with 6 unsent Reels')
            nav(A, '#j.scopec'); A.wait_for_selector('h1:has-text("Scope Unsent")')
            btn(A, 'Edit scope').click(); A.wait_for_selector('.modal')
            A.locator('.modal .sub-card .between:has-text("Instagram") button:has-text("Remove platform")').click()
            btn(A, 'Save changes').click(); A.wait_for_selector('#scope-impact.warn')
            check('the 6 unsent pieces will be removed' in A.locator('#scope-impact').inner_text(), 'removing a type with only unsent pieces asks for confirmation')
            btn(A, 'Confirm and save').click(); toast(A, 'Project updated')
            # A 'Project updated' toast from the previous scope edit can still be on screen, so poll the server until the save lands.
            for _ in range(20):
                sc = state(A)
                left = [a for a in sc['influencers']['scopeci']['assignments'].values() if a['platform'] == 'instagram' and not a.get('removed')]
                if not left and [c['type'] for c in sc['projects']['scopec']['content']] == ['post']: break
                A.wait_for_timeout(250)
            check([c['type'] for c in sc['projects']['scopec']['content']] == ['post'] and not left, 'confirmed: Instagram left the scope and its 6 unsent pieces were removed')
            # PH-014: quantity 0 or a decimal is refused, not saved as 1.
            nav(A, '#p.' + PID + '.projects'); btn(A, 'New project').first.click(); A.wait_for_selector('.modal')
            A.fill('#pj-name', 'Zero Check'); A.select_option('#pj-msa', index=1); A.click('.modal .opt:has-text("Vaseline")')
            btn(A, 'Add deliverable').click(); A.click('.modal .pop button:has-text("Content")'); A.click('.modal .pop button:has-text("Instagram")')
            for bad in ('0', '2,5', ''):
                A.locator('.modal .sub-card input[inputmode="numeric"]').first.fill(bad)
                btn(A, 'Create project').click(); A.wait_for_selector('#pj-qty-err')
                check(A.locator('.modal .sub-card input.invalid').count() == 1 and A.locator('.modal').count() == 1, 'quantity %r refused with a message on the field' % bad)
            check(not [v for v in state(A)['projects'].values() if v['name'] == 'Zero Check'], 'no project saved with a 0, decimal or empty quantity')
            shot(A, 'h17c_qty_zero')
            A.locator('.modal .sub-card input[inputmode="numeric"]').first.fill('3')
            btn(A, 'Create project').click(); A.wait_for_selector('h1:has-text("Zero Check")')
            zc = [v for v in state(A)['projects'].values() if v['name'] == 'Zero Check']
            check(zc and zc[0]['content'][0]['qty'] == 3, 'a valid quantity still saves as typed (3)')

            print('18. Short screenshot names, creator types outside the scope (PH-013, PH-017)', flush=True)
            sp = state(A)['projects'][PRID]
            check(any(re.match(r'^Unilever_Vaseline-Elidor_SummerGlow_elif\.yilmaz_IG-Reels_\d{8}\.png$', v['name']) for v in state(A)['files'].values() if v['folder'] == 'Content Screenshots'), 'PH-013: the existing screenshot keeps its name after the project was renamed')
            LONGP = 'Dove Yaz Işıltısı Güneşli Günlerde Özgüven ve Bakım Çağrısı İçin Sık İçerik Serisi 2026'
            at = '2026-10-20T10:00:00.000Z'
            ok1 = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/shotp', 'data': {'name': LONGP, 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 2}], 'creators': [{'tier': 'nano', 'count': 3}], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 1, 'approvedAt': at}, 'createdAt': at}})['status'] == 200
            asg = {'s%d' % n: {'platform': 'instagram', 'type': 'reels', 'createdAt': '2026-10-2%dT10:00:00.000Z' % n, 'review': {'status': 'approved'}} for n in (1, 2)}
            ok2 = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/shotpi', 'data': {'name': 'Sule Caglar', 'partnershipId': PID, 'projectId': 'shotp', 'state': 'approved', 'order': 1, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': 'sule.caglar', 'followers': 48200, 'er': 4}}, 'assignments': asg, 'createdAt': at}})['status'] == 200
            check(ok1 and ok2, 'project with a %d-character Turkish name, nano-only scope and a micro creator with 2 approved Reels' % len(LONGP))
            nav(A, '#j.shotp.submission'); A.wait_for_selector('button:has-text("Content submitted")')
            for k in range(2):
                A.wait_for_function('n => Array.from(document.querySelectorAll("tbody button")).filter(b => b.textContent.includes("Content submitted")).length === n', arg=2 - k, timeout=10000)
                A.locator('tr:has-text("Sule Caglar") button:has-text("Content submitted")').first.click()
                A.fill('#pub-url', 'https://www.instagram.com/reel/sc%d/' % k)
                A.locator('.modal input[type=file]').set_input_files(str(FIX / 'shot1.png')); A.wait_for_selector('.modal img[alt="Screenshot preview"]')
                btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=20000)
            A.wait_for_timeout(500)
            sf = sorted([v for v in state(A)['files'].values() if v['folder'] == 'Content Screenshots' and v.get('projectId') == 'shotp'], key=lambda v: v['createdAt'])
            nm = [v['name'] for v in sf]
            check(len(nm) == 2 and all(len(n) <= 100 for n in nm) and all(len(n.split('_')[2]) <= 40 for n in nm), 'PH-013: screenshot names at most 100 characters, project part at most 40: %s' % [(n, len(n)) for n in nm])
            check(len(nm) == 2 and all(re.match(r'^Unilever_Vaseline-Elidor_DoveYaz[A-Za-z0-9]+_sule\.caglar_IG-Reels_\d{8}(_2)?\.png$', n) for n in nm), 'PH-013: names keep partnership, brands, handle, type and date, Turkish letters cleaned')
            check(len(nm) == 2 and not nm[0].endswith('_2.png') and nm[1] == nm[0][:-4] + '_2.png', 'PH-013: second piece of the same creator, type and day gets _2 instead of replacing the first screenshot')
            check(all(v.get('version', 1) == 1 and v['verified'] for v in sf), 'PH-013: both screenshots are separate first versions, verified')
            A.locator('tr:has-text("Sule Caglar") button:has-text("Edit")').first.click()
            A.locator('.modal input[type=file]').set_input_files(str(FIX / 'shot0.png')); A.wait_for_selector('.modal img[alt="Screenshot preview"]')
            btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=20000); A.wait_for_timeout(500)
            sf2 = [v for v in state(A)['files'].values() if v['folder'] == 'Content Screenshots' and v.get('projectId') == 'shotp']
            new_ = max(sf2, key=lambda v: v['createdAt'])
            check(len(sf2) == 3 and new_['name'] in nm and new_.get('version') == 2, 'PH-013: replacing a screenshot keeps its own name as version 2 (%s v%s)' % (new_['name'], new_.get('version')))
            shot(A, 'h18a_short_names')
            # PH-017: the micro creator in a nano-only scope is shown on its own row, for the agency and the brand.
            dl_ = A.locator('#deliv-table tr:has-text("Microinfluencer")')
            check(dl_.count() == 1 and 'not in scope' in dl_.inner_text() and '1' in dl_.inner_text(), 'PH-017: Remaining deliverables lists Microinfluencer "not in scope" (%s)' % (dl_.inner_text().replace('\n', ' ') if dl_.count() else None))
            check(A.locator('#deliv-table tr:has-text("Nanoinfluencer")').count() == 1, 'PH-017: the nano target row stays')
            nav(B, '#j.shotp'); B.wait_for_selector('#deliv-table')
            check(B.locator('#deliv-table tr:has-text("Microinfluencer"):has-text("not in scope")').count() == 1, 'PH-017: the brand sees the same "not in scope" row')
            shot(B, 'h18b_brand_not_in_scope')
            ok3 = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/tierp', 'data': {'name': 'Tier Check', 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 3}], 'creators': [{'tier': 'nano', 'count': 3}], 'status': 'active', 'masterfile': {'created': True, 'status': 'draft', 'round': 0, 'createdAt': at}, 'createdAt': at}})['status'] == 200
            nav(A, '#j.tierp.masterfile'); A.wait_for_selector('button:has-text("Add influencer")')
            btn(A, 'Add influencer').click(); A.wait_for_selector('.modal')
            A.fill('#inf-name', 'Micro Tester')
            if A.locator('#inf-h-instagram').count() == 0:
                A.locator('.modal .opt:has-text("Instagram")').click()
            A.fill('#inf-h-instagram', 'micro.tester'); A.fill('#inf-f-instagram', '48200')
            A.wait_for_selector('#inf-tier-scope')
            wtxt = A.locator('#inf-tier-scope').inner_text()
            check('Microinfluencers are not in this project' in wtxt and '3 nano creators' in wtxt, 'PH-017: adding a micro creator to a nano-only scope shows a warning in the window: %s' % wtxt[:140])
            shot(A, 'h18c_tier_warning')
            A.locator('.modal .opt:has-text("Nanoinfluencer")').click()
            check(A.locator('#inf-tier-scope').count() == 0, 'PH-017: no warning for a creator type in the scope')
            A.locator('.modal .opt:has-text("Microinfluencer")').click()
            btn(A, 'Add to masterfile').click(); A.wait_for_selector('.modal', state='detached', timeout=10000)
            check(any(v['name'] == 'Micro Tester' and v['tier'] == 'micro' and v['projectId'] == 'tierp' for v in state(A)['influencers'].values()), 'PH-017: the warning does not block, the micro creator is added')
            check(A.locator('#mf-head .badge:has-text("not in scope"), .badge:has-text("Micro 1 · not in scope")').count() >= 1, 'PH-017: masterfile header shows Micro 1 · not in scope')

            print('19. Reopened masterfile keeps the plan, removed creators keep their results, %4,37 (PH-021, PH-022, PH-020)', flush=True)
            sp = state(A)['projects'][PRID]
            at = '2026-10-20T10:00:00.000Z'
            okp = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/reop', 'data': {'name': 'Reopen Check', 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 4}], 'creators': [{'tier': 'micro', 'count': 3}], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 2, 'approvedAt': at}, 'createdAt': at}})['status'] == 200
            def rinf(iid, name, handle, order, asg):
                return api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/' + iid, 'data': {'name': name, 'partnershipId': PID, 'projectId': 'reop', 'state': 'approved', 'order': order, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': handle, 'followers': 30000, 'er': 4}}, 'assignments': asg, 'createdAt': at}})['status'] == 200
            ok_a = rinf('reopa', 'Ayla Demir', 'ayla.demir', 1, {'a1': {'platform': 'instagram', 'type': 'reels', 'createdAt': at, 'review': {'status': 'approved'}, 'publish': {'status': 'live', 'url': 'https://www.instagram.com/reel/ay1/'}, 'perf': {'views': 50000, 'likes': 900}}, 'a2': {'platform': 'instagram', 'type': 'reels', 'createdAt': '2026-10-21T10:00:00.000Z', 'review': {'status': 'submitted'}}})
            ok_b = rinf('reopb', 'Bora Tan', 'bora.tan', 2, {'b1': {'platform': 'instagram', 'type': 'reels', 'createdAt': at, 'review': {'status': 'approved'}, 'publish': {'status': 'live', 'url': 'https://www.instagram.com/reel/bo1/'}, 'perf': {'views': 88000, 'likes': 1200}}})
            check(okp and ok_a and ok_b, 'approved masterfile (round 2) with 2 creators, 2 live Reels with data and 1 in review')
            nav(A, '#j.reop.masterfile'); A.wait_for_selector('button:has-text("Reopen for changes")')
            btn(A, 'Reopen for changes').click(); A.wait_for_selector('.modal')
            check('stay as they are' in A.locator('.modal').inner_text() and 'round 3' in A.locator('.modal').inner_text(), 'PH-021: reopen dialog says the plan stays and names round 3')
            A.locator('.modal button:has-text("Reopen")').click(); A.wait_for_selector('.modal', state='detached')
            A.wait_for_selector('button:has-text("Add influencer")')
            mf = state(A)['projects']['reop']['masterfile']
            check(mf['status'] == 'in_review' and mf['round'] == 3 and mf.get('roundOpen') is True and mf.get('approvedAt') == at, 'PH-021: reopening opens round 3 and keeps the earlier approval date (%s)' % {k: mf.get(k) for k in ('status', 'round', 'roundOpen')})
            # PH-020: a Turkish percent sign in front of the ER is read, stored as typed by hand.
            btn(A, 'Add influencer').click(); A.wait_for_selector('.modal')
            A.fill('#inf-name', 'Ceren Ok')
            if A.locator('#inf-h-instagram').count() == 0:
                A.locator('.modal .opt:has-text("Instagram")').click()
            A.fill('#inf-h-instagram', 'ceren.ok'); A.fill('#inf-f-instagram', '31.000'); A.fill('#inf-e-instagram', '%4,37')
            btn(A, 'Add to masterfile').click(); A.wait_for_selector('.modal', state='detached', timeout=10000)
            cer = [v for v in state(A)['influencers'].values() if v['name'] == 'Ceren Ok']
            ig_ = cer[0]['platforms']['instagram'] if cer else {}
            check(cer and ig_.get('er') == 4.37 and ig_.get('erSource') == 'manual' and cer[0]['state'] == 'draft', 'PH-020: ER "%%4,37" accepted and stored as 4.37, manual (%s)' % ig_.get('er'))
            btn(A, 'Add influencer').click(); A.wait_for_selector('.modal')
            A.fill('#inf-name', 'Bad Er')
            if A.locator('#inf-h-instagram').count() == 0:
                A.locator('.modal .opt:has-text("Instagram")').click()
            A.fill('#inf-h-instagram', 'bad.er'); A.fill('#inf-e-instagram', 'yüksek'); btn(A, 'Add to masterfile').click()
            toast(A, 'Use a number like 4,37 or %4,37')
            check(True, 'PH-020: an unreadable ER explains the format with an example')
            btn(A, 'Cancel').click(); A.wait_for_selector('.modal', state='detached')
            # PH-021: the match page stays open with the plan; the new creator waits.
            nav(A, '#j.reop.match'); A.wait_for_selector('#match-reopened')
            check('1 creator awaiting approval' in A.locator('#match-reopened').inner_text(), 'PH-021: match page open while reopened, banner counts 1 creator awaiting approval')
            check(A.locator('select[aria-label="Content to assign to Ayla Demir"]').count() == 1 and A.locator('select[aria-label="Content to assign to Bora Tan"]').count() == 1, 'PH-021: approved creators keep their plan and can be assigned')
            cr = A.locator('tr:has-text("Ceren Ok")')
            check(cr.count() == 1 and 'awaiting approval' in cr.inner_text() and cr.locator('select').count() == 0, 'PH-021: the new creator is listed as awaiting approval, without assign controls')
            A.select_option('select[aria-label="Content to assign to Bora Tan"]', 'instagram:reels')
            A.locator('tr:has-text("Bora Tan") button:has-text("Assign")').click(); toast(A, 'assigned to Bora Tan')
            check(len(state(A)['influencers']['reopb']['assignments']) == 2, 'PH-021: assigning while reopened is saved')
            line = A.locator('#stage-line').inner_text()
            check('Stage 1 of 5' not in line and 'Reopened · 1 creator waiting' in line, 'PH-021: agency progress card is not "Stage 1" and says reopened (%s)' % line)
            shot(A, 'h19a_match_reopened')
            nav(B, '#j.reop.masterfile'); B.wait_for_selector('#stage-line')
            bline = B.locator('#stage-line').inner_text()
            check('Stage 1 of 5' not in bline and 'Reopened · agency is adding creators' in bline and 'Ceren Ok' not in B.content(), 'PH-021/PH-032: brand progress card is not "Stage 1", says reopened, and the unsent new creator stays hidden (%s)' % bline)
            B.wait_for_selector('text=round 3')
            check(B.locator('.badge:has-text("round 3")').count() == 1, 'PH-021: brand sees round 3 right after reopening')
            check(B.locator('#mf-count').inner_text().startswith('2 creators'), 'PH-021: brand creator count only counts rows it sees (%s)' % B.locator('#mf-count').inner_text())
            nav(B, '#j.reop.match'); B.wait_for_selector('#match-reopened')
            check(B.locator('tr:has-text("Ayla Demir")').count() == 1 and B.locator('tr:has-text("Ceren Ok")').count() == 0, 'PH-021: brand sees the plan; the unsent draft stays hidden')
            shot(B, 'h19b_brand_match_reopened')
            # PH-022: removing a creator with live content keeps the brand's results.
            nav(B, '#j.reop.performance'); B.wait_for_selector('.kpi:has-text("Views")')
            before = (B.locator('.kpi:has-text("Live content") .v').inner_text(), B.locator('.kpi:has-text("Views") .v').first.inner_text())
            nav(A, '#j.reop.masterfile'); A.wait_for_selector('button[aria-label="Remove Bora Tan"]')
            A.locator('button[aria-label="Remove Bora Tan"]').click(); A.wait_for_selector('.modal')
            body = A.locator('.modal').inner_text()
            check('2 assigned pieces (1 live, 1 not started)' in body and 'removed creator' in body, 'PH-022: remove dialog counts the pieces and says live results stay: %s' % body.replace('\n', ' ')[:200])
            A.locator('.modal button:has-text("Remove")').last.click(); A.wait_for_selector('.modal', state='detached')
            A.wait_for_timeout(600)
            check(state(A)['influencers']['reopb'].get('removed') is True, 'PH-022: creator removed on the server')
            evs = [e for d in state(A).get('audit', {}).values() for e in (d.get('events') or {}).values() if e.get('act') == 'influencer.remove' and e.get('refName') == 'Bora Tan']
            check(evs and (evs[-1].get('meta') or {}).get('live') == 1 and '1 live' in evs[-1]['text'], 'PH-022: influencer.remove event carries the piece counts')
            B.wait_for_timeout(800); nav(B, '#j.reop.performance'); B.wait_for_selector('.kpi:has-text("Views")')
            after = (B.locator('.kpi:has-text("Live content") .v').inner_text(), B.locator('.kpi:has-text("Views") .v').first.inner_text())
            check(before == after and before[0] == '2', 'PH-022: brand Live content and Views unchanged after the removal (%s → %s)' % (before, after))
            check(B.locator('tr:has-text("Bora Tan") .badge:has-text("removed creator")').count() >= 1, 'PH-022: brand Performance marks Bora Tan as removed creator')
            shot(B, 'h19c_brand_perf_removed')
            nav(B, '#d.j-reop'); B.wait_for_selector('#dash-creators')
            check(B.locator('#dash-creators tr:has-text("Bora Tan") .badge:has-text("removed creator")').count() == 1, 'PH-022: brand dashboard keeps Bora Tan, marked removed creator')
            check('138K' == B.locator('.kpi:has-text("Views") .v').first.inner_text(), 'PH-022: dashboard views still count both live Reels (%s)' % B.locator('.kpi:has-text("Views") .v').first.inner_text())
            shot(B, 'h19d_brand_dash_removed')
            # Restore brings the creator back with the plan, not as a draft.
            nav(A, '#j.reop.masterfile'); A.wait_for_selector('button:has-text("Show removed creators")')
            btn(A, 'Show removed creators (1)').click(); A.locator('tr:has-text("Bora Tan") button:has-text("Restore")').click()
            toast(A, 'Creator restored with their content')
            rb = state(A)['influencers']['reopb']
            check(rb.get('removed') is False and rb['state'] == 'approved' and len([a for a in rb['assignments'].values() if not a.get('removed')]) == 2, 'PH-022: Restore keeps the approval, assignments and live content')
            # The first submit after reopening stays in round 3.
            A.locator('button:has-text("Submit for review")').click(); toast(A, 'Masterfile resubmitted')
            A.wait_for_timeout(500)
            mf = state(A)['projects']['reop']['masterfile']
            check(mf['round'] == 3 and mf.get('roundOpen') is False, 'PH-021: submitting after reopening stays in round 3 (%s)' % mf['round'])
            shot(A, 'h19e_reopen_submitted')
            # PH-020: an ER written as %3,8 in the Excel list is read and kept as typed, not replaced by Fetch.
            A.click('#mf-import'); A.wait_for_selector('.modal:has-text("Import influencers")')
            A.locator('.modal button:has-text("Choose Excel or CSV") + input[type=file]').set_input_files(str(FIX / 'creators_pct.xlsx'))
            A.wait_for_selector('#imp-table')
            check(A.locator('#imp-table .badge:has-text("Ready")').count() == 1 and 'not a number' not in A.locator('#imp-table').inner_text(), 'PH-020: import preview reads "%3,8" without a warning')
            A.click('#imp-run'); A.wait_for_selector('.modal', state='detached', timeout=20000)
            pe = {}
            for _ in range(40):
                pe = next((v for v in state(A)['influencers'].values() if v['name'] == 'Pct Er'), {})
                if pe and (pe['platforms']['instagram'].get('fetched') or {}).get('followers'): break
                A.wait_for_timeout(500)
            pig = pe.get('platforms', {}).get('instagram', {})
            check(pig.get('er') == 3.8 and pig.get('erSource') == 'manual' and (pig.get('fetched') or {}).get('followers'), 'PH-020: imported ER 3.8 kept as manual after Fetch (%s, %s)' % (pig.get('er'), pig.get('erSource')))

            print('20. Two people edit the same creator at once (PH-024)', flush=True)
            okc = api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/conc1', 'data': {'name': 'Sule Ozturk', 'partnershipId': PID, 'projectId': 'tierp', 'state': 'draft', 'order': 99, 'tier': 'micro', 'comments': {}, 'assignments': {}, 'createdAt': at,
                'platforms': {'instagram': {'enabled': True, 'handle': 'sule.oz', 'followers': 15000, 'er': 3.2, 'fSource': 'apify', 'erSource': 'apify', 'fetched': None}, 'tiktok': {'enabled': True, 'handle': 'sule.tt', 'followers': 23400, 'er': 5, 'fSource': 'apify', 'erSource': 'apify', 'fetched': None}}}})['status'] == 200
            check(okc, 'creator with Instagram and TikTok numbers from Apify seeded')
            def open_edit(pg):
                nav(pg, '#j.tierp.masterfile'); pg.wait_for_selector('button[aria-label="Edit Sule Ozturk"]', timeout=12000)
                pg.locator('button[aria-label="Edit Sule Ozturk"]').click(); pg.wait_for_selector('#inf-f-tiktok')
            def conc():
                return state(A)['influencers']['conc1']['platforms']['tiktok']
            open_edit(A); open_edit(D)
            A.fill('#inf-f-tiktok', '99000'); btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=10000)
            D.wait_for_function('() => document.querySelector("#inf-f-tiktok").value === "99000"', timeout=12000)
            check(D.locator('#inf-remote').count() == 1 and 'TikTok followers' in D.locator('#inf-remote').inner_text(), "PH-024: the second person's open window shows the new followers and says someone else saved")
            shot(D, 'h20a_concurrent_notice')
            D.fill('#inf-e-tiktok', '7,1'); btn(D, 'Save').click(); D.wait_for_selector('.modal', state='detached', timeout=10000)
            D.wait_for_timeout(500); t = conc()
            check(t['followers'] == 99000 and t['fSource'] == 'manual' and t['er'] == 7.1 and t['erSource'] == 'manual', 'PH-024: both changes stay: followers 99000 (manual) from one person, ER 7.1 from the other (%s)' % {k: t.get(k) for k in ('followers', 'fSource', 'er', 'erSource')})
            ig = state(A)['influencers']['conc1']['platforms']['instagram']
            check(ig['followers'] == 15000 and ig['fSource'] == 'apify' and ig['er'] == 3.2, 'PH-024: fields nobody touched keep their values and Apify source')
            # Even when the other person's window has not heard of the change yet, it sends only its own fields.
            open_edit(A); open_edit(D)
            D.route('**/api/db/sync*', lambda r: r.abort())
            A.fill('#inf-f-instagram', '16500'); btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=10000)
            D.wait_for_timeout(1500)
            check(D.input_value('#inf-f-instagram') == '15000', 'PH-024: with sync held back, the second window still shows the old 15000')
            D.fill('#inf-e-instagram', '3,9'); btn(D, 'Save').click(); D.wait_for_selector('.modal', state='detached', timeout=10000)
            D.unroute('**/api/db/sync*'); D.wait_for_timeout(600)
            ig = state(A)['influencers']['conc1']['platforms']['instagram']
            check(ig['followers'] == 16500 and ig['fSource'] == 'manual' and ig['er'] == 3.9, 'PH-024: a stale window does not write back the old followers (%s, %s, ER %s)' % (ig['followers'], ig['fSource'], ig['er']))
            # Same field, changed by both: the second save stops and shows the saved value first.
            open_edit(A); open_edit(D)
            D.fill('#inf-f-tiktok', '130000')
            A.fill('#inf-f-tiktok', '120000'); btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=10000)
            D.wait_for_selector('#inf-remote', timeout=12000)
            check(D.input_value('#inf-f-tiktok') == '130000', 'PH-024: the field you are typing in is not overwritten by the other save')
            btn(D, 'Save').click(); D.wait_for_selector('#inf-conflict')
            ctext = D.locator('#inf-conflict').inner_text()
            check('changed while you were editing' in ctext and '120,000' in ctext and '130,000' in ctext, 'PH-024: second save warns with the saved value and yours: %s' % ctext.replace('\n', ' ')[:160])
            D.wait_for_timeout(400)
            check(conc()['followers'] == 120000 and D.locator('.modal').count() == 1, 'PH-024: nothing was overwritten by the first click; the window stays open')
            shot(D, 'h20b_concurrent_conflict')
            btn(D, 'Save').click(); D.wait_for_selector('.modal', state='detached', timeout=10000)
            D.wait_for_timeout(500); t = conc()
            check(t['followers'] == 130000 and t['er'] == 7.1, 'PH-024: saving again after the warning keeps yours and the earlier ER (%s, %s)' % (t['followers'], t['er']))
            # Opening and saving without changes writes nothing.
            open_edit(A); before_v = state(A)['influencers']['conc1'].get('updatedAt')
            btn(A, 'Save').click(); A.wait_for_selector('.modal', state='detached', timeout=10000); A.wait_for_timeout(400)
            check(state(A)['influencers']['conc1'].get('updatedAt') == before_v, 'PH-024: Save without changes writes nothing')

            print('21. Same post link on two pieces (PH-028) and Turkish search (PH-026)', flush=True)
            at = '2026-10-22T10:00:00.000Z'
            okl = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/linkp', 'data': {'name': 'Link Check', 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 4}], 'creators': [{'tier': 'micro', 'count': 2}], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 1, 'approvedAt': at}, 'createdAt': at}})['status'] == 200
            def lasg(n, live=None):
                a = {'platform': 'instagram', 'type': 'reels', 'createdAt': '2026-10-2%dT10:00:00.000Z' % n, 'review': {'status': 'approved'}}
                if live: a['publish'] = {'status': 'live', 'url': live, 'postedDate': '2026-10-25', 'at': '2026-10-25T10:00:00.000Z'}; a['perf'] = {'views': 88000, 'likes': 4000, 'source': 'manual'}
                return a
            okl = okl and api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/linkpi', 'data': {'name': 'İpek Işıklı', 'partnershipId': PID, 'projectId': 'linkp', 'state': 'approved', 'order': 1, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': 'ipek.isikli', 'followers': 40000, 'er': 4}}, 'assignments': {'l1': lasg(1, 'https://www.instagram.com/reel/KIS001/'), 'l2': lasg(2)}, 'createdAt': at}})['status'] == 200
            okl = okl and api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/linkpg', 'data': {'name': 'Ilgın Ağaoğlu', 'partnershipId': PID, 'projectId': 'linkp', 'state': 'approved', 'order': 2, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': 'ilgin.agaoglu', 'followers': 30000, 'er': 4}}, 'assignments': {'g1': lasg(3)}, 'createdAt': at}})['status'] == 200
            check(okl, 'project with İpek Işıklı (one live Reels, one approved) and Ilgın Ağaoğlu (one approved) seeded')
            pub = lambda url: {'op': 'update', 'path': 'influencers/linkpi', 'data': {'assignments': {'l2': {'publish': {'status': 'live', 'url': url, 'postedDate': '2026-10-26', 'at': '2026-10-26T10:00:00.000Z'}}}}}
            r = api(A, '/api/db/op', pub(' https://instagram.com/REEL/kis001?igsh=abc123 '))
            check(r['status'] == 409 and 'already saved' in (r['body'] or {}).get('message', str(r['body'])), 'PH-028: server refuses the same post (other casing, no www, ?igsh=, spaces) on a second piece of the same creator (%s)' % r['status'])
            r = api(A, '/api/db/op', pub('https://www.instagram.com/accounts/login/?next=%2Freel%2FKIS002%2F'))
            check(r['status'] == 409, 'PH-028: server refuses an Instagram sign-in link as a post link (%s)' % r['status'])
            check(not state(A)['influencers']['linkpi']['assignments']['l2'].get('publish'), 'PH-028: nothing was written by the refused saves')
            nav(A, '#j.linkp.submission'); A.wait_for_selector('tr:has-text("İpek Işıklı") button:has-text("Content submitted")', timeout=12000)
            A.locator('tr:has-text("İpek Işıklı") button:has-text("Content submitted")').click()
            A.fill('#pub-url', 'https://www.instagram.com/reel/KIS001')
            A.wait_for_selector('#pub-dup.crit')
            check('İpek Işıklı' in A.locator('#pub-dup').inner_text() and A.locator('#pub-save').is_disabled(), 'PH-028: the same creator\'s second piece is blocked and the window names the piece that already uses the link')
            shot(A, 'h21a_same_link_blocked')
            A.fill('#pub-url', 'https://www.instagram.com/accounts/login/?next=/reel/KIS002/'); btn(A, 'Save').click(); toast(A, 'sign-in page')
            check(A.locator('.modal').count() == 1 and not state(A)['influencers']['linkpi']['assignments']['l2'].get('publish'), 'PH-028: a sign-in link is refused in the window as "not a post link"')
            A.fill('#pub-url', 'https://www.instagram.com/reel/sc0/')
            A.wait_for_selector('#pub-dup.warn')
            check('Sule Caglar' in A.locator('#pub-dup').inner_text() and ' in ' in A.locator('#pub-dup').inner_text(), 'PH-028: a link used in another project shows a warning naming the creator and project: %s' % A.locator('#pub-dup').inner_text()[:140])
            btn(A, 'Cancel').click(); A.wait_for_selector('.modal', state='detached')
            A.locator('tr:has-text("Ilgın Ağaoğlu") button:has-text("Content submitted")').click()
            A.fill('#pub-url', 'https://www.instagram.com/reel/KIS001/?igsh=collab')
            A.wait_for_selector('#pub-dup.warn')
            check('Instagram Collab' in A.locator('#pub-dup').inner_text(), 'PH-028: another creator with the same link (Collab) sees a warning, not a block')
            shot(A, 'h21b_collab_warning')
            btn(A, 'Save').click(); A.wait_for_selector('#pub-save:has-text("Save anyway")')
            check(A.locator('.modal').count() == 1 and not state(A)['influencers']['linkpg']['assignments']['g1'].get('publish'), 'PH-028: the first Save only asks; nothing written yet')
            btn(A, 'Save anyway').click(); A.wait_for_selector('.modal', state='detached', timeout=15000); A.wait_for_timeout(400)
            g1 = state(A)['influencers']['linkpg']['assignments']['g1']
            check((g1.get('publish') or {}).get('status') == 'live', 'PH-028: after "Save anyway" the Collab piece is saved')
            check(api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/linkpg', 'data': {'assignments': {'g1': {'perf': {'views': 88000, 'likes': 4000, 'source': 'manual'}}}}})['status'] == 200, 'the Collab piece gets the same 88.000 views')
            nav(A, '#j.linkp.performance'); A.wait_for_selector('.kpi:has-text("Views")', timeout=12000); A.wait_for_timeout(400)
            kv = A.locator('.kpi:has-text("Views") .s').first.inner_text()
            check(kv.replace('.', '').replace(',', '') == '88000', 'PH-028: Performance counts the shared post once: Views %s (not 176.000)' % kv)
            shot(A, 'h21c_performance_once')
            nav(A, '#d.all'); A.wait_for_selector('tr:has-text("Ilgın Ağaoğlu")', timeout=12000)
            rg, ri = A.locator('tr:has-text("Ilgın Ağaoğlu")').first.inner_text(), A.locator('tr:has-text("İpek Işıklı")').first.inner_text()
            check('88' in ri and '88' not in rg, 'PH-028: Dashboards count the shared post once, on the piece posted first (İpek: %s | Ilgın: %s)' % (ri.replace('\n', ' ')[:90], rg.replace('\n', ' ')[:90]))
            shot(A, 'h21f_dashboards_once')
            # PH-026: Turkish letters in search
            def search(pg, q):
                pg.fill('#global-search', ''); pg.fill('#global-search', q); pg.wait_for_timeout(250)
                return pg.locator('.search-res').inner_text() if pg.locator('.search-res').count() else ''
            for q in ('ışıklı', 'IŞIKLI', 'isikli', 'ılgın', 'ağaoğlu', 'agaoglu'):
                res_ = search(A, q)
                check(('İpek Işıklı' in res_) if 'ik' in q or 'ık' in q or 'IK' in q else ('Ilgın Ağaoğlu' in res_), 'PH-026: agency search "%s" finds the creator' % q)
            shot(A, 'h21d_search_turkish')
            nav(B, '#home'); B.wait_for_selector('#global-search', timeout=12000)
            check('Ilgın Ağaoğlu' in search(B, 'ılgın') and 'İpek Işıklı' in search(B, 'ışıklı'), 'PH-026: brand search "ılgın" and "ışıklı" find the creators')
            shot(B, 'h21e_brand_search_turkish')
            nav(A, '#activity'); A.wait_for_selector('#act-q', timeout=12000); A.fill('#act-q', 'AĞAOĞLU'); A.wait_for_timeout(300)
            check('Ağaoğlu' in A.locator('main').inner_text(), 'PH-026: the activity filter uses the same Turkish matching')

            print('22. Final approval below the creator scope (PH-050)', flush=True)
            sp = state(A)['projects'][PRID]
            at = '2026-11-16T09:00:00.000Z'
            def kinf(iid, prid, name, handle, tier, order):
                return api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/' + iid, 'data': {'name': name, 'partnershipId': PID, 'projectId': prid, 'state': 'approved', 'submittedRound': 1, 'order': order, 'tier': tier, 'platforms': {'instagram': {'enabled': True, 'handle': handle, 'followers': 8000 if tier == 'nano' else 40000, 'er': 4}}, 'createdAt': at}})['status'] == 200
            def kproj(prid, name):
                return api(A, '/api/db/op', {'op': 'set', 'path': 'projects/' + prid, 'data': {'name': name, 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 3}], 'creators': [{'tier': 'nano', 'count': 2}, {'tier': 'micro', 'count': 1}], 'status': 'active', 'masterfile': {'created': True, 'status': 'in_review', 'round': 1, 'submittedAt': at}, 'createdAt': at}})['status'] == 200
            # One nano creator listed twice (same handle, PH-007) must count once: Nano 1 of 2.
            ok_ = kproj('kshort', 'Kış Bakımı Kapsam') and kinf('ks1', 'kshort', 'Nil Su', 'nil.su', 'nano', 1) and kinf('ks2', 'kshort', 'Nil Su (2)', 'NIL.SU', 'nano', 2) and kinf('ks3', 'kshort', 'Mete Han', 'mete.han', 'micro', 3)
            check(ok_, 'project asks for 2 nano + 1 micro; 3 approved rows, one nano creator listed twice')
            nav(B, '#j.kshort.masterfile'); B.wait_for_selector('button:has-text("Final approval")', timeout=12000)
            btn(B, 'Final approval').click(); B.wait_for_selector('#confirm-note')
            note_ = B.locator('#confirm-note').inner_text()
            check('Scope: 2 nano requested, 1 approved' in note_ and 'micro' not in note_, 'PH-050: the final approval window names the gap: %s' % note_[:120])
            fbtn = B.locator('.modal button:has-text("Final approval")')
            check(fbtn.is_disabled(), 'PH-050: final approval needs the "scope incomplete" tick first')
            shot(B, 'h22a_scope_short_modal')
            B.check('#confirm-ack')
            check(fbtn.is_enabled(), 'PH-050: after the tick the button is enabled')
            fbtn.click(); B.wait_for_selector('text=Final approval ·', timeout=10000)
            check(state(A)['projects']['kshort']['masterfile']['status'] == 'approved', 'PH-050: approval with the scope incomplete is stored (no server rule changed)')
            A.wait_for_timeout(600)
            fev = [e for d in state(A).get('audit', {}).values() for e in (d.get('events') or {}).values() if e.get('act') == 'masterfile.final_approve' and e.get('prid') == 'kshort']
            check(fev and 'scope incomplete' in fev[0]['text'] and (fev[0].get('meta') or {}).get('scopeIncomplete') == [{'tier': 'nano', 'count': 2, 'approved': 1}], 'PH-050: the activity log records the approval with "scope incomplete": %s' % (fev[0]['text'] if fev else None))
            nav(A, '#j.kshort.masterfile'); A.wait_for_selector('#mf-scope-short', timeout=12000)
            check('2 nano requested, 1 approved' in A.locator('#mf-scope-short').inner_text(), 'PH-050: the agency sees the warning in the masterfile header')
            nrow = re.sub(r'\s+', ' ', A.locator('#deliv-table tr:has-text("Nanoinfluencer")').inner_text()).strip()
            check(A.locator('.badge:has-text("Nano 1/2")').count() == 1 and nrow.endswith(' 1') and '1 approved' in nrow, 'PH-050: the duplicate counts once in the header (Nano 1/2) and in Remaining deliverables: %s' % nrow)
            shot(A, 'h22b_agency_scope_short')
            check(B.locator('#mf-scope-short').count() == 0, 'PH-050: the header warning is agency-side only')
            # Complete scope: the window is unchanged (no note, no tick).
            ok_ = kproj('kfull', 'Kapsam Tam') and kinf('kf1', 'kfull', 'Ada Nur', 'ada.nur', 'nano', 1) and kinf('kf2', 'kfull', 'Ece Nur', 'ece.nur', 'nano', 2) and kinf('kf3', 'kfull', 'Can Er', 'can.er', 'micro', 3)
            nav(B, '#j.kfull.masterfile'); B.wait_for_selector('button:has-text("Final approval")', timeout=12000)
            btn(B, 'Final approval').click(); B.wait_for_selector('.modal')
            check(ok_ and B.locator('#confirm-note').count() == 0 and B.locator('#confirm-ack').count() == 0 and B.locator('.modal button:has-text("Final approval")').is_enabled(), 'PH-050: with the scope complete the window has no note and no tick')
            B.locator('.modal button:has-text("Cancel")').click()

            print('23. Server hardening: own member record and late change requests (PH-061, PH-053)', flush=True)
            bid = api(B, '/api/me')['body']['id']
            mp = 'members/' + bid
            before = api(B, '/api/db/doc?path=' + mp)['body']
            check(before.get('exists') is True, 'brand can read its own member record')
            for bad in ({'role': 'owner', 'accountType': 'agency'}, {'inviteIds': {'forged': True}}, {'email': 'someone@else.test'}, {'joinedAt': '2020-01-01T00:00:00.000Z'}, {'name': 'x' * 200}):
                r = api(B, '/api/db/op', {'op': 'update', 'path': mp, 'data': bad})
                check(r['status'] == 403, 'PH-061: brand update of own member record with %s refused (got %s)' % (sorted(bad), r['status']))
            r = api(B, '/api/db/op', {'op': 'set', 'path': mp, 'data': {'inviteIds': {}, 'email': 'buyer@unilever.test'}})
            check(r['status'] == 403, 'PH-061: brand cannot replace its member record with set (got %s)' % r['status'])
            check(api(B, '/api/db/op', {'op': 'delete', 'path': mp})['status'] == 403, 'PH-061: brand cannot delete its member record')
            check(api(B, '/api/db/op', {'op': 'set', 'path': 'members/someoneelse', 'data': {'name': 'x'}})['status'] == 403, 'PH-061: brand cannot write another member record')
            r = api(B, '/api/db/op', {'op': 'update', 'path': mp, 'data': {'name': 'Buyer Display', 'updatedAt': '2026-11-29T10:00:00.000Z'}})
            check(r['status'] == 200, 'PH-061: brand may update a display name on its own record (got %s)' % r['status'])
            after = api(B, '/api/db/doc?path=' + mp)['body']['data']
            check(after.get('inviteIds') == before['data'].get('inviteIds') and after.get('email') == before['data'].get('email') and 'role' not in after and 'accountType' not in after, 'PH-061: invitations and email on the record unchanged')
            acc_ = api(B, '/api/me')['body']['access']
            check(acc_.get('type') == 'customer' and acc_['accounts'].get(PID) == 'admin', 'PH-061: brand access unchanged (%s)' % acc_)
            # PH-053: after final approval the brand cannot open a new change request; a plain note and the review flow stay.
            ck = lambda kind, n: {'comments': {'late' + n: {'text': 'Late ' + kind, 'kind': kind, 'resolved': kind == 'note', 'round': 1, 'by': bid, 'role': 'customer', 'at': '2026-11-29T10:00:00.000Z'}}}
            check(state(A)['projects']['kshort']['masterfile']['status'] == 'approved', 'kshort is final-approved')
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/ks3', 'data': ck('change', '1')})
            check(r['status'] == 403, 'PH-053: new change request after final approval refused (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/ks3', 'data': ck('changes', '2')})
            check(r['status'] == 403, 'PH-053: any non-note kind after final approval refused (got %s)' % r['status'])
            ks3 = state(A)['influencers']['ks3']
            check(not any(c.get('kind') != 'note' and not c.get('resolved') for c in (ks3.get('comments') or {}).values()), 'PH-053: the agency sees no open change on the approved creator')
            check(state(A)['projects']['kfull']['masterfile']['status'] == 'in_review', 'kfull is still in review')
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/kf3', 'data': dict(ck('change', '3'), state='commented', decided={'by': bid, 'role': 'customer', 'at': '2026-11-29T10:00:00.000Z'})})
            check(r['status'] == 200, 'PH-053: during review the brand still requests changes (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/kf3', 'data': {'comments': {'late3': {'resolved': True, 'resolvedBy': bid, 'resolvedAt': '2026-11-29T10:01:00.000Z'}}}})
            check(r['status'] == 200, 'PH-053: resolving an existing comment still allowed (got %s)' % r['status'])
            # PH-076: the server sets who, as what and when on everything the brand writes; the label follows the author.
            today = time.strftime('%Y-%m-%d', time.gmtime())
            old = '2025-01-01T12:00:00.000Z'
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/kf3', 'data': {'state': 'commented', 'decided': {'by': bid, 'role': 'agency', 'at': old}, 'comments': {'forged76': {'text': 'QA76 forged role', 'kind': 'note', 'resolved': True, 'round': 1, 'by': bid, 'role': 'agency', 'at': old}}}})
            check(r['status'] == 200, 'PH-076: brand comment with a forged role and date is accepted and corrected (got %s)' % r['status'])
            kf3 = state(A)['influencers']['kf3']; fc = (kf3.get('comments') or {}).get('forged76') or {}
            check(fc.get('by') == bid and fc.get('role') == 'customer' and str(fc.get('at', '')).startswith(today), 'PH-076: stored comment is the brand, customer, server time (%s, %s)' % (fc.get('role'), fc.get('at')))
            dc = kf3.get('decided') or {}
            check(dc.get('by') == bid and dc.get('role') == 'customer' and str(dc.get('at', '')).startswith(today), 'PH-076: stored decision is the brand, customer, server time (%s)' % dc)
            lc = (kf3.get('comments') or {}).get('late3') or {}
            check(lc.get('role') == 'customer' and str(lc.get('at', '')).startswith(today) and str(lc.get('resolvedAt', '')).startswith(today), 'PH-076: earlier brand comment and its resolution also carry server time (%s, %s)' % (lc.get('at'), lc.get('resolvedAt')))
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/kf3', 'data': {'comments': {'forged76b': {'text': 'QA76 someone else', 'kind': 'note', 'resolved': True, 'by': 'someoneelse', 'role': 'agency', 'at': old}}}})
            check(r['status'] == 403, 'PH-076: a comment in another person\'s name is still refused (got %s)' % r['status'])
            # A comment stored before this fix (written here by the owner) shows its author's real account type.
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/kf3', 'data': {'comments': {'legacy76': {'text': 'QA76 legacy label', 'kind': 'note', 'resolved': True, 'round': 1, 'by': bid, 'role': 'agency', 'at': '2026-11-29T09:00:00.000Z'}}}})
            check(r['status'] == 200, 'PH-076: legacy-shaped comment prepared')
            for P_, who in ((A, 'agency'), (B, 'brand')):
                nav(P_, '#j.kfull.masterfile'); P_.wait_for_selector('#inf-row-kf3', timeout=12000)
                P_.locator('#inf-row-kf3 button:has-text("comment")').first.click(); P_.wait_for_selector('.cmt:has-text("QA76 forged role")', timeout=12000)
                fl = P_.locator('.cmt:has-text("QA76 forged role") .c-meta').inner_text(); ll = P_.locator('.cmt:has-text("QA76 legacy label") .c-meta').inner_text()
                check('Customer' in fl and 'Agency' not in fl and '2025' not in fl and '1 Jan' not in fl, 'PH-076: %s sees the forged comment as Customer with today\'s date (%r)' % (who, fl))
                check('Customer' in ll and 'Agency' not in ll, 'PH-076: %s sees the legacy comment labelled by its author: Customer (%r)' % (who, ll))
                check('QA76 forged role' in P_.locator('.thread .cmt').last.inner_text(), 'PH-076: %s sees the forged comment last, not at the top' % who)
                shot(P_, 'h23_%s_comment_label' % who)

            print('24. Typed-in ER on the Performance window is the ER everyone sees (PH-063)', flush=True)
            sp = state(A)['projects'][PRID]
            at = '2026-10-23T10:00:00.000Z'
            oke = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/erp', 'data': {'name': 'ER Check', 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 2}], 'creators': [{'tier': 'micro', 'count': 2}], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 1, 'approvedAt': at}, 'createdAt': at}})['status'] == 200
            def einf(iid, name, handle, order, url, perf):
                a = {'platform': 'instagram', 'type': 'reels', 'createdAt': at, 'review': {'status': 'approved'}, 'publish': {'status': 'live', 'url': url, 'postedDate': '2026-10-25', 'at': '2026-10-25T10:00:00.000Z'}, 'perf': perf}
                return api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/' + iid, 'data': {'name': name, 'partnershipId': PID, 'projectId': 'erp', 'state': 'approved', 'order': order, 'tier': 'micro', 'platforms': {'instagram': {'enabled': True, 'handle': handle, 'followers': 50000, 'er': 3}}, 'assignments': {iid + 'r': a}, 'createdAt': at}})['status'] == 200
            oke = oke and einf('erpa', 'Deniz Ay', 'deniz.ay', 1, 'https://www.instagram.com/reel/ERP001/', {'views': 100000, 'likes': 1000, 'comments': 20, 'source': 'public metrics'})
            oke = oke and einf('erpb', 'Selin Ok', 'selin.ok', 2, 'https://www.instagram.com/reel/ERP002/', {'views': 250000, 'likes': 5000, 'source': 'manual'})
            check(oke, 'project with Deniz Ay (public metrics) and Selin Ok (manual, no ER) live')
            nav(A, '#j.erp.performance'); A.wait_for_selector('tr:has-text("Deniz Ay") button:has-text("Update data")', timeout=12000)
            A.locator('tr:has-text("Deniz Ay") button:has-text("Update data")').click(); A.wait_for_selector('.modal')
            A.fill('.modal input[aria-label^="Views"]', '1.250.000'); A.fill('.modal input[aria-label^="Likes"]', '12.500'); A.fill('.modal input[aria-label^="Comments"]', ''); A.fill('.modal input[aria-label^="ER"]', '4,5')
            btn(A, 'Save data').click(); A.wait_for_selector('.modal', state='detached', timeout=20000); A.wait_for_timeout(500)
            pf = state(A)['influencers']['erpa']['assignments']['erpar']['perf']
            check(pf.get('er') == 4.5 and pf.get('views') == 1250000 and pf.get('likes') == 12500, 'PH-063: Turkish input stored as views 1250000, likes 12500, ER 4.5 (%s, %s, %s)' % (pf.get('views'), pf.get('likes'), pf.get('er')))
            check(pf.get('source') == 'public metrics + manual', 'PH-063: source no longer says public metrics alone: %r' % pf.get('source'))
            check(state(A)['influencers']['erpb']['assignments']['erpbr']['perf'].get('source') == 'manual', 'PH-063: the untouched creator keeps its source')
            row = A.locator('table.tbl tr:has-text("Deniz Ay"):has(button:has-text("Update data"))')
            erc = row.locator('td').nth(3)
            check(erc.inner_text().startswith('4.50%'), 'PH-063: agency Performance data table shows the typed ER: %r' % erc.inner_text())
            mk = erc.locator('.er-man')
            check(mk.count() == 1 and '1.00%' in (mk.get_attribute('title') or ''), 'PH-063: agency sees the manual mark with the calculated 1.00%% as a hint (%r)' % (mk.get_attribute('title') if mk.count() else None))
            check('public metrics + manual' in row.inner_text(), 'PH-063: agency source badge reads public metrics + manual')
            check(A.locator('table.tbl tr:has-text("Selin Ok"):has(button:has-text("Update data")) td').nth(3).inner_text().strip() == '2.00%', 'PH-063: empty ER is still calculated: Selin Ok 2.00%')
            ctr = A.locator('table.tbl tr:has-text("Deniz Ay"):not(:has(button))').first
            check('4.50%' in ctr.inner_text(), 'PH-063: Creators table shows 4.50%% for Deniz Ay (%s)' % re.sub(r'\s+', ' ', ctr.inner_text()))
            # Weighted by views: (4.5% x 1,250,000 + 5,000) / 1,500,000 = 4.08%
            kv = A.locator('.kpi:has-text("Engagement rate") .v').inner_text()
            check(kv == '4.08%', 'PH-063: project ER weights the typed ER by views: %s (expected 4.08%%)' % kv)
            shot(A, 'h24a_agency_typed_er')
            nav(A, '#d.i-erpa'); A.wait_for_selector('#creator-content', timeout=12000)
            cc = A.locator('#creator-content tbody tr').first.locator('td').nth(11)
            check(cc.inner_text().startswith('4.50%') and cc.locator('.er-man').count() == 1, 'PH-063: agency creator dashboard shows 4.50%% with the manual mark (%r)' % cc.inner_text())
            nav(A, '#d.j-erp'); A.wait_for_selector('#dash-creators', timeout=12000)
            check('4.50%' in A.locator('#dash-creators tbody tr:has-text("Deniz Ay")').inner_text(), 'PH-063: project dashboard creator row shows 4.50%')
            B.wait_for_timeout(800); nav(B, '#j.erp.performance'); B.wait_for_selector('.kpi:has-text("Engagement rate")', timeout=12000)
            check(B.locator('.kpi:has-text("Engagement rate") .v').inner_text() == '4.08%', 'PH-063: brand sees the same project ER 4.08%')
            brow = B.locator('table.tbl tr:has-text("Deniz Ay")').last
            check(brow.locator('td').nth(3).inner_text().strip() == '4.50%', 'PH-063: brand sees 4.50%% for Deniz Ay (%r)' % brow.locator('td').nth(3).inner_text())
            check(B.locator('.er-man').count() == 0 and 'public metrics' not in B.locator('main').inner_text() and 'manual' not in brow.inner_text(), 'PH-063: brand sees no source or manual mark')
            shot(B, 'h24b_brand_typed_er')
            nav(B, '#d.i-erpa'); B.wait_for_selector('#creator-content', timeout=12000)
            bc = B.locator('#creator-content tbody tr').first.locator('td').nth(11)
            check(bc.inner_text().strip() == '4.50%' and B.locator('.er-man').count() == 0, 'PH-063: brand creator dashboard shows 4.50%% without the mark (%r)' % bc.inner_text())

            print('25. Approved content can be reopened before posting (PH-069), unknown reach shows a dash (PH-010)', flush=True)
            sp = state(A)['projects'][PRID]
            at = '2026-11-20T10:00:00.000Z'
            okr = api(A, '/api/db/op', {'op': 'set', 'path': 'projects/rvw', 'data': {'name': 'Review Reopen', 'partnershipId': PID, 'msaId': sp['msaId'], 'brandIds': sp['brandIds'], 'content': [{'platform': 'instagram', 'type': 'reels', 'qty': 2}, {'platform': 'tiktok', 'type': 'post', 'qty': 1}], 'creators': [{'tier': 'micro', 'count': 2}], 'status': 'active', 'masterfile': {'created': True, 'status': 'approved', 'round': 1, 'approvedAt': at}, 'createdAt': at}})['status'] == 200
            def rvinf(iid, name, plat, asg, order):
                return api(A, '/api/db/op', {'op': 'set', 'path': 'influencers/' + iid, 'data': {'name': name, 'partnershipId': PID, 'projectId': 'rvw', 'state': 'approved', 'order': order, 'tier': 'micro', 'platforms': {plat: {'enabled': True, 'handle': iid + '.x', 'followers': 40000, 'er': 3}}, 'assignments': asg, 'createdAt': at}})['status'] == 200
            rv0 = {'status': 'submitted', 'current': 'v1', 'submittedAt': at, 'versions': {'v1': {'url': 'https://drive.google.com/file/d/rvw1', 'note': '', 'at': at}}, 'comments': {'c0': {'text': 'Logo daha görünür olsun', 'kind': 'change', 'resolved': True, 'by': bid, 'role': 'customer', 'at': at}}}
            okr = okr and rvinf('rva', 'Çağla Er', 'instagram', {'ra1': {'platform': 'instagram', 'type': 'reels', 'createdAt': at, 'review': rv0}}, 1)
            okr = okr and rvinf('rvb', 'Çağrı Işık', 'tiktok', {'rb1': {'platform': 'tiktok', 'type': 'post', 'createdAt': at, 'review': {'status': 'approved'}, 'publish': {'status': 'live', 'url': 'https://www.tiktok.com/@cagri/video/901', 'postedDate': '2026-11-22', 'at': at}, 'perf': {'views': 88000, 'likes': 4000, 'comments': 120, 'source': 'public metrics'}}}, 2)
            check(okr, 'project with one preview waiting for the brand and one live TikTok without reach')
            piece = lambda: state(A)['influencers']['rva']['assignments']['ra1']
            rowsel = '#review-table tr:has-text("Çağla Er")'
            nav(B, '#j.rvw.review'); B.wait_for_selector(rowsel + ' button:has-text("Approve")', timeout=12000)
            check(B.locator('.reopen-note').count() == 0, 'PH-069: no reopen note while the piece waits for the brand')
            B.locator(rowsel + ' button:has-text("Approve")').click(); toast(B, 'Content approved')
            B.wait_for_selector(rowsel + ' .reopen-note')
            check('Ask the agency to reopen it' in B.locator(rowsel).inner_text() and B.locator('.reopen-note').count() == 1 and B.locator('#review-table button:has-text("Reopen")').count() == 0, 'PH-069: the brand sees how to ask for a change on the approved piece only, and no Reopen button')
            shot(B, 'h25a_brand_approved_note')
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/rva', 'data': {'assignments': {'ra1': {'review': {'status': 'submitted'}}}}})
            check(r['status'] == 403, 'PH-069: the server still refuses a brand reopening its approval (%s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/rva', 'data': {'assignments': {'ra1': {'review': {'reopened': {'by': bid, 'role': 'customer', 'at': at}}}}}})
            check(r['status'] == 403, 'PH-069: the brand cannot write the reopen mark either (%s)' % r['status'])
            dv = (piece().get('review') or {}).get('decided') or {}
            check(dv.get('role') == 'customer' and dv.get('by') == bid and not str(dv.get('at', '')).startswith('2025'), 'PH-076: the brand approval of the preview is recorded as customer (%s)' % dv)
            # An agency View member sees no Reopen button; Edit brings it.
            nav(A, '#team'); A.wait_for_selector('text=Agency team')
            A.select_option('select[aria-label="Role for mira@gamesmedya.test"]', 'member'); toast(A, 'Role updated')
            A.wait_for_selector('select[aria-label="Access for mira@gamesmedya.test"]'); A.select_option('select[aria-label="Access for mira@gamesmedya.test"]', 'view'); toast(A, 'Access set to View')
            D.wait_for_selector('#view-only', timeout=12000)
            nav(D, '#j.rvw.review'); D.wait_for_selector(rowsel, timeout=12000)
            check('Approved' in D.locator(rowsel).inner_text() and D.locator('#review-table button:has-text("Reopen")').count() == 0, 'PH-069: an agency View member sees the approved piece without a Reopen button')
            r = api(D, '/api/db/op', {'op': 'update', 'path': 'influencers/rva', 'data': {'assignments': {'ra1': {'review': {'status': 'submitted'}}}}})
            check(r['status'] == 403, 'PH-069: the server refuses the View member too (%s)' % r['status'])
            A.select_option('select[aria-label="Access for mira@gamesmedya.test"]', 'edit'); toast(A, 'Access set to Edit')
            D.wait_for_selector(rowsel + ' button:has-text("Reopen for review")', timeout=12000)
            check(True, 'PH-069: a Member with Edit gets the Reopen button')
            # D opens the posting window, then the owner reopens the piece: the older window must not post it.
            nav(D, '#j.rvw.submission'); D.locator('tr:has-text("Çağla Er") button:has-text("Content submitted")').click(); D.wait_for_selector('#pub-url')
            nav(A, '#j.rvw.review'); A.wait_for_selector(rowsel + ' button:has-text("Reopen for review")', timeout=12000)
            check(A.locator('#review-table tr:has-text("Çağrı Işık") button:has-text("Reopen")').count() == 0, 'PH-069: no Reopen button on a live piece')
            shot(A, 'h25b_agency_reopen_button')
            A.locator(rowsel + ' button:has-text("Reopen for review")').click(); A.wait_for_selector('.modal')
            check('approves it or asks for changes again' in A.locator('.modal').inner_text() and piece()['review']['status'] == 'approved', 'PH-069: a confirmation window explains it, nothing is written before the confirmation')
            shot(A, 'h25c_reopen_confirm')
            A.locator('.modal button:has-text("Reopen for review")').click(); A.wait_for_selector('.modal', state='detached'); toast(A, 'Reopened.')
            A.wait_for_selector(rowsel + ' .badge:has-text("Awaiting customer")')
            rv = piece()['review']; mine_ = api(A, '/api/me')['body']['id']
            check(rv['status'] == 'submitted' and rv['reopened'].get('by') == mine_ and rv['reopened'].get('at'), 'PH-069: the piece waits for the brand again, with who and when')
            check(rv['current'] == 'v1' and rv['versions'] == rv0['versions'] and rv['comments'] == rv0['comments'], 'PH-069: preview versions and comments are unchanged')
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'influencers/rva', 'data': {'assignments': {'ra1': {'review': {'comments': {'pv76': {'text': 'QA76 preview note', 'kind': 'note', 'resolved': True, 'version': 'v1', 'by': bid, 'role': 'agency', 'at': '2025-01-01T12:00:00.000Z'}}}}}}})
            pc = ((piece().get('review') or {}).get('comments') or {}).get('pv76') or {}
            check(r['status'] == 200 and pc.get('role') == 'customer' and str(pc.get('at', '')).startswith(time.strftime('%Y-%m-%d', time.gmtime())), 'PH-076: content preview comment from the brand stored as customer with server time (%s, %s, %s)' % (r['status'], pc.get('role'), pc.get('at')))
            D.wait_for_timeout(1200)
            D.fill('#pub-url', 'https://www.instagram.com/reel/RVW001/'); D.click('#pub-save'); toast(D, 'reopened for review')
            check(not piece().get('publish'), 'PH-069: a posting window opened before the reopening does not post the piece')
            D.locator('.modal button:has-text("Cancel")').click()
            A.wait_for_timeout(600)
            ev = [e for d in state(B).get('audit', {}).values() for e in (d.get('events') or {}).values() if e.get('act') == 'preview.reopen' and e.get('prid') == 'rvw']
            check(len(ev) == 1 and ev[0].get('by') == mine_ and ev[0].get('at') and 'Çağla Er' in ev[0]['text'], 'PH-069: the activity log records the reopening with who and when, visible to the brand (%s)' % (ev[0]['text'] if ev else None))
            B.wait_for_selector(rowsel + ' button:has-text("Approve")', timeout=12000)
            check(B.locator(rowsel + ' button:has-text("Comment")').count() == 1 and B.locator('.reopen-note').count() == 0, 'PH-069: the brand gets Approve and Comment again')
            B.locator(rowsel + ' button:has-text("Comment")').click(); B.locator('#review-table textarea').fill('Başlık değişsin'); btn(B, 'Request changes').click()
            B.wait_for_selector(rowsel + ' .badge:has-text("Changes requested")')
            check(piece()['review']['status'] == 'changes', 'PH-069: after the reopening the brand can ask for changes')
            # PH-010: project Performance, reach known for nobody yet.
            for pg, who in ((A, 'agency'), (B, 'brand')):
                nav(pg, '#j.rvw.performance'); pg.wait_for_selector('.kpi:has-text("Reach")', timeout=12000)
                kp = pg.locator('.kpi:has(.l:text-is("Reach"))')
                crow = pg.locator('table.tbl tr:has-text("Çağrı Işık")').first.locator('td')
                check(kp.locator('.v').inner_text() == '—' and kp.locator('.s').inner_text() == 'no data', 'PH-010: %s project Performance, Reach KPI is — with "no data"' % who)
                check(crow.nth(4).inner_text() == '88,000' and crow.nth(5).inner_text() == '—' and crow.nth(7).inner_text() == '4.68%', 'PH-010: %s Creators table, views 88,000, reach —, ER unchanged (%s)' % (who, [crow.nth(n).inner_text() for n in (4, 5, 7)]))
            shot(B, 'h25d_brand_reach_unknown')
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'influencers/rvb', 'data': {'assignments': {'rb1': {'perf': {'reach': 0}}}}})
            B.wait_for_function('() => [...document.querySelectorAll(".kpi")].some(k => k.querySelector(".l").textContent === "Reach" && k.querySelector(".v").textContent === "0")', timeout=12000)
            check(r['status'] == 200 and B.locator('table.tbl tr:has-text("Çağrı Işık")').first.locator('td').nth(5).inner_text() == '0', 'PH-010: a reported reach of 0 stays 0')

            print('26. The brand cannot forge or bloat the activity log (PH-074)', flush=True)
            import datetime as _dt
            bid = api(B, '/api/me')['body']['id']
            now_ = _dt.datetime.now(_dt.timezone.utc); today = now_.strftime('%Y%m%d'); at_ = now_.strftime('%Y-%m-%dT%H:%M:%S.000Z')
            ev_ = lambda eid, **kw: dict({'id': eid, 'at': at_, 'by': bid, 'role': 'customer', 'act': 'influencer.approve', 'text': 'Approved creator QA', 'pid': PID}, **kw)
            forge = {'e1': ev_('e1', act='finance.invoice', text='Invoice GM-2026-099 marked as paid (QA forged)', role='agency:owner')}
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/qa-forge-1', 'data': {'events': forge}})
            check(r['status'] == 403, 'PH-074: brand set on audit/qa-forge-1 refused (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/qa-big-1', 'data': {'pad': 'x' * 900000, 'events': {}}})
            check(r['status'] in (403, 413), 'PH-074: brand 900 KB junk document refused (got %s)' % r['status'])
            day = today + '_37'
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/' + day, 'data': {'date': now_.strftime('%Y-%m-%d'), 'shard': 37, 'createdAt': at_, 'events': {'f1': ev_('f1', act='finance.invoice')}}})
            check(r['status'] == 403, 'PH-074: finance.* event refused on a valid day shard (got %s)' % r['status'])
            nopid = ev_('n1'); del nopid['pid']
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/' + day, 'data': {'date': now_.strftime('%Y-%m-%d'), 'shard': 37, 'createdAt': at_, 'events': {'n1': nopid}}})
            check(r['status'] == 403, 'PH-074: brand event without pid refused (got %s)' % r['status'])
            for bad, why in (({'scope': 'agency'}, 'agency scope'), ({'pid': 'not-my-partnership'}, 'foreign partnership'), ({'act': 'project.create'}, 'agency act'), ({'text': 'x' * 3000}, 'oversized text'), ({'pad': 'x'}, 'extra event field'), ({'at': '2026-01-02T10:00:00.000Z'}, 'event dated on another day')):
                r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/' + day, 'data': {'date': now_.strftime('%Y-%m-%d'), 'shard': 37, 'createdAt': at_, 'events': {'b1': ev_('b1', **bad)}}})
                check(r['status'] == 403, 'PH-074: brand event with %s refused (got %s)' % (why, r['status']))
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/' + day, 'data': {'date': now_.strftime('%Y-%m-%d'), 'shard': 37, 'createdAt': at_, 'note': 'x', 'events': {'k1': ev_('k1')}}})
            check(r['status'] == 403, 'PH-074: extra document field on set refused (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/20200101_00', 'data': {'date': '2020-01-01', 'shard': 0, 'createdAt': at_, 'events': {'o1': ev_('o1', at='2020-01-01T10:00:00.000Z')}}})
            check(r['status'] == 403, 'PH-074: a shard of a long-past day refused (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'set', 'path': 'audit/' + day, 'data': {'date': now_.strftime('%Y-%m-%d'), 'shard': 37, 'createdAt': at_, 'events': {'ok74': ev_('ok74', ref='qa74', refName='QA 74', text='Approved creator QA 74')}}})
            check(r['status'] == 200, 'PH-074: the brand own approval event on the day shard is accepted (got %s)' % r['status'])
            r = api(B, '/api/db/op', {'op': 'update', 'path': 'audit/' + day, 'data': {'pad': 'x', 'events': {'ok75': ev_('ok75')}}})
            check(r['status'] == 403, 'PH-074: update with a field besides events refused (got %s)' % r['status'])
            A.wait_for_timeout(600)
            aev = [e for d in state(A).get('audit', {}).values() for e in (d.get('events') or {}).values()]
            mine74 = [e for e in aev if e.get('ref') == 'qa74']
            check(len(mine74) == 1 and mine74[0].get('by') == bid and mine74[0].get('role') == 'customer', 'PH-074: exactly one line in the agency log, by the brand (%s)' % len(mine74))
            check(not any('QA forged' in str(e.get('text')) or (e.get('by') == bid and str(e.get('act', '')).startswith('finance.')) for e in aev), 'PH-074: no forged finance line in the agency log')
            st_a = state(A).get('audit', {})
            check('qa-forge-1' not in st_a and 'qa-big-1' not in st_a, 'PH-074: no stray audit documents were created')
            # The real app paths still log: the brand's approvals and comments from earlier steps reached the agency log.
            acts_b = {e.get('act') for e in aev if e.get('by') == bid}
            check({'influencer.approve', 'preview.approve'} <= acts_b, 'PH-074: brand approvals made in the app are still logged (%s)' % sorted(acts_b))
            nopid_ = sorted({e.get('act') for e in aev if e.get('by') == bid and not e.get('pid')})
            check(set(nopid_) <= {'auth.login', 'auth.password'}, 'PH-074: every brand event names a partnership, except the server sign-in lines (%s)' % nopid_)
            # A brand dashboard export is logged against its partnership.
            nav(B, '#dashboards'); B.wait_for_selector('#dash-creators tbody tr', timeout=12000)
            with B.expect_download():
                btn(B, 'Export CSV').click()
            B.wait_for_timeout(1500)
            ex = [e for d in state(A).get('audit', {}).values() for e in (d.get('events') or {}).values() if e.get('act') == 'dashboard.export' and e.get('by') == bid]
            check(len(ex) >= 1 and all(e.get('pid') == PID for e in ex), 'PH-074: the brand dashboard export is logged with its partnership (%s)' % [e.get('pid') for e in ex])
            check(B.evaluate('() => JSON.parse(localStorage.getItem("gm-audit-outbox") || "[]").length') == 0, 'PH-074: the brand outbox is empty (nothing stuck)')
            # Readers and the agency view are unchanged; the agency owner can still write any shard.
            r = api(A, '/api/db/op', {'op': 'update', 'path': 'audit/' + day, 'data': {'events': {'own74': {'id': 'own74', 'at': at_, 'by': None, 'act': 'settings.update', 'scope': 'agency', 'text': 'Owner check'}}}})
            check(r['status'] == 200, 'PH-074: the agency owner still writes the log (got %s)' % r['status'])
            check(not any(e.get('id') == 'own74' for d in state(B).get('audit', {}).values() for e in (d.get('events') or {}).values()), 'PH-074: agency-only lines still stay hidden from the brand')
            nav(A, '#activity'); A.wait_for_selector('#act-q', timeout=12000); A.fill('#act-q', 'QA 74'); A.wait_for_timeout(400)
            shot(A, 'h26_activity_after_forgery')

            # PH-084: page and tab changes are history entries; Back and Forward move between them.
            nav(B, '#p.' + PID); B.wait_for_selector('h1')
            nav(B, '#j.' + PRID + '.masterfile'); B.wait_for_selector('#deliv-table')
            hist0 = B.evaluate('() => history.length')
            B.locator('.tabs [role=tab]:has-text("Content review")').click(); B.wait_for_selector('#review-table')
            check(B.evaluate('() => location.hash') == '#j.' + PRID + '.review' and B.evaluate('() => history.length') == hist0 + 1, 'PH-084: a tab change adds one history entry')
            B.locator('.tabs [role=tab]:has-text("Content review")').click(); B.wait_for_timeout(300)
            check(B.evaluate('() => history.length') == hist0 + 1, 'PH-084: clicking the open tab again adds no entry')
            B.go_back(); B.wait_for_selector('#deliv-table', timeout=8000)
            check(B.evaluate('() => location.hash') == '#j.' + PRID + '.masterfile' and B.locator('.tabs [role=tab][aria-selected=true]').inner_text().find('Masterfile') >= 0, 'PH-084: Back returns to the masterfile tab')
            B.go_forward(); B.wait_for_selector('#review-table', timeout=8000)
            check(B.evaluate('() => location.hash') == '#j.' + PRID + '.review', 'PH-084: Forward opens Content review again')
            B.go_back(); B.wait_for_selector('#deliv-table', timeout=8000); B.go_back(); B.wait_for_timeout(700)
            check(B.evaluate('() => location.hash') == '#p.' + PID and B.url.startswith(BASE) and '/login' not in B.url, 'PH-084: a second Back returns to the partnership page, still signed in (%s)' % B.url)
            check(B.locator('h1').first.inner_text().strip() != '', 'PH-084: the previous page is rendered after Back')
            shot(B, 'h27_brand_after_back')
            # A dialog with typed text: Back asks first, "keep editing" keeps the dialog and the text.
            # PH-085: start from a clean page (no search text or open result list left by earlier steps) and a dialog that is really open.
            if A.locator('#global-search').count():
                A.fill('#global-search', ''); A.keyboard.press('Escape'); A.evaluate('() => document.activeElement && document.activeElement.blur()')
            nav(A, '#partnerships'); A.wait_for_selector('h1:has-text("Partnerships")')
            nav(A, '#home'); A.wait_for_selector('h1:has-text("Overview")'); A.wait_for_timeout(300)
            btn(A, 'New partnership').first.click(); A.wait_for_selector('.modal #np-name', state='visible', timeout=8000)
            check(A.locator('.modal #np-name').count() == 1 and A.evaluate('() => location.hash') in ('', '#home') and (A.locator('#global-search').count() == 0 or A.input_value('#global-search') == ''), 'PH-085: the New partnership dialog is open on a clean Overview page before Back is pressed')
            A.fill('#np-name', 'Geri Tuşu Testi')
            asked = []
            A.once('dialog', lambda d: (asked.append(d.message), d.dismiss()))
            A.go_back(); A.wait_for_timeout(700)
            check(len(asked) == 1 and 'Discard' in asked[0], 'PH-084: Back with typed text asks before discarding (%s)' % asked)
            check(A.locator('#np-name').count() == 1 and A.input_value('#np-name') == 'Geri Tuşu Testi', 'PH-084: keep editing leaves the dialog and the typed name')
            shot(A, 'h27_agency_back_keeps_dialog')
            A.once('dialog', lambda d: d.accept())
            A.go_back(); A.wait_for_timeout(700)
            check(A.locator('#np-name').count() == 0 and A.evaluate('() => location.hash') == '#partnerships', 'PH-084: discarding closes the dialog and goes back')
            check(not any(v.get('name') == 'Geri Tuşu Testi' for v in state(A)['partnerships'].values()), 'PH-084: nothing was created by the discarded dialog')
            btn(A, 'New partnership').first.click(); A.wait_for_selector('#np-name')
            asked2 = []
            A.once('dialog', lambda d: (asked2.append(d.message), d.dismiss()))
            A.go_back(); A.wait_for_timeout(700)
            check(not asked2 and A.locator('#np-name').count() == 0, 'PH-084: an untouched dialog closes on Back without asking')
            # PH-085: text typed the instant the dialog appears (before the page settles) still counts as typed.
            nav(A, '#home'); A.wait_for_selector('h1:has-text("Overview")'); A.wait_for_timeout(300)
            A.evaluate('''() => new Promise(res => {
              const mo = new MutationObserver(() => { const el = document.querySelector('.modal #np-name'); if (!el) return; mo.disconnect();
                const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(el, 'Hızlı yazım'); el.dispatchEvent(new Event('input', { bubbles: true })); res(); });
              mo.observe(document.body, { childList: true, subtree: true });
              Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'New partnership').click(); })''')
            A.wait_for_selector('.modal #np-name', state='visible', timeout=8000)
            asked3 = []
            A.once('dialog', lambda d: (asked3.append(d.message), d.dismiss()))
            A.go_back(); A.wait_for_timeout(700)
            check(len(asked3) == 1 and A.locator('#np-name').count() == 1 and A.input_value('#np-name') == 'Hızlı yazım', 'PH-085: text typed as the dialog opens still asks before Back discards it (%s)' % asked3)
            A.once('dialog', lambda d: d.accept())
            A.go_back(); A.wait_for_timeout(700)
            check(A.locator('#np-name').count() == 0, 'PH-085: discarding the fast-typed dialog closes it')
        except Exception as e:
            print('ERROR', type(e).__name__, e, flush=True)
            if not isinstance(e, Fail):
                traceback.print_exc()
                results.append((False, 'suite stopped early: ' + type(e).__name__))  # a crash must never read as "0 failed"
            for nm, pg in (('A', A), ('B', B)):
                try: shot(pg, 'zz_failure_' + nm)
                except Exception: pass
        finally:
            browser.close()
    real = [e for e in errors if 'favicon' not in e and 'net::ERR_FAILED' not in e and 'status of 401' not in e and 'status of 403' not in e and 'status of 400' not in e and 'status of 409' not in e]
    print('\nConsole/page errors (%d):' % len(real))
    for e in real[:30]:
        print('  ', e[:300])
    passed = sum(1 for r in results if r[0])
    print('\nRESULT: %d passed, %d failed' % (passed, len(results) - passed))
    sys.exit(0 if passed == len(results) and not real else 1)

if __name__ == '__main__':
    main()
