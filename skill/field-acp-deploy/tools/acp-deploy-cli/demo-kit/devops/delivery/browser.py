from runtime import *
sys.path.insert(0,str(d.root/'work'/run/'lib'))
from playwright.sync_api import sync_playwright
version=sys.argv[2]
sha=(d.out/('release-'+version+'.txt')).read_text().strip()
url='http://'+d.ip['A']+':32101/'
with sync_playwright() as p:
    b=p.chromium.launch(channel='chrome',headless=True)
    page=b.new_page(viewport={'width':1280,'height':800})
    response=page.goto(url,wait_until='networkidle',timeout=25000)
    assert response.status==200
    assert page.locator('h1').inner_text()=='v'+version
    assert sha[:12] in page.locator('code').inner_text()
    page.screenshot(path=str(d.out/('live-'+version+'.png')))
    print(url,page.locator('h1').inner_text(),sha[:12])
    b.close()
