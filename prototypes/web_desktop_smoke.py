"""Exercise the embedded renderer and Python bridge using a temporary card."""
import io
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from intake_settings import Preferences
from updates import UpdateSession


def check_installed(api_type, create_window, engine):
    """Check the installed bridge, graphics runtime and verified copy on either OS."""
    import webview
    if sys.platform=="darwin" and sys.stderr:
        import faulthandler
        faulthandler.dump_traceback_later(90,exit=True)
    with tempfile.TemporaryDirectory(prefix="card-desk-install-") as temp:
        root=Path(temp)
        card,library=root/"Card",root/"Library"
        (card/"DCIM").mkdir(parents=True)
        library.mkdir()
        photo=card/"DCIM"/"capture.jpg"
        Image.new("RGB",(48,32),"#176b60").save(photo)
        with patch("updates.state_dir",return_value=root/"updates"):
            updates=UpdateSession()
        updates.set_automatic(False)
        api=api_type(Preferences(str(card),str(library),scan_statistics=True),updates=updates)
        module=sys.modules[api_type.__module__]
        page=module.desktop_page()
        page=page.replace('<meta charset="utf-8">','''<meta charset="utf-8"><script>
            window.smokeErrors=[];
            window.addEventListener("error",e=>smokeErrors.push(e.message));
            const logError=console.error.bind(console);
            console.error=(...args)=>{smokeErrors.push(args.map(String).join(" "));logError(...args);};
        </script>''',1)
        with patch.object(module,"desktop_page",return_value=page):
            window=create_window(api)
        failures=[]
        def exercise():
            def until(expression):
                if sys.stdout:
                    print(f"Installed renderer check: {expression}", flush=True)
                deadline=time.monotonic()+45
                while time.monotonic()<deadline:
                    if window.evaluate_js(expression): return
                    time.sleep(.1)
                details=window.evaluate_js("""JSON.stringify({body:document.body.innerText.slice(0,1800),
                    bridge:!!window.pywebview?.api,state:document.readyState,report:document.querySelector('#report')?.textContent,
                    scan:document.querySelector('#scanMessage')?.textContent,errors:window.smokeErrors})""")
                raise AssertionError(f"{expression} timed out: {details}")
            try:
                shoot=".shoot" if engine=="edgechromium" else ".shoot,.fallback-shoot"
                until("document.querySelector('#scan')?.disabled===false && !document.querySelector('#charts').hidden")
                assert not window.evaluate_js("!!document.querySelector('.shoot,.fallback-shoot')")
                window.evaluate_js("document.querySelector('#openImport').click();document.querySelector('#settingsButton').click()")
                until("document.querySelector('#settingsDialog').open")
                assert window.evaluate_js("""const field=document.querySelector('[name=scan_statistics]');
                    const toggle=()=>field.dispatchEvent(new KeyboardEvent('keydown',{altKey:true,key:'g',bubbles:true}));
                    toggle(); const off=!field.checked && document.activeElement===field;
                    toggle(); off && field.checked && document.activeElement===field""")
                window.evaluate_js("document.querySelector('#updatesPanel').open=true;document.querySelector('#checkUpdates').click()")
                until("!document.querySelector('#restartUpdates').hidden && !document.querySelector('#automaticUpdates').checked")
                window.evaluate_js("document.querySelector('#settingsCancel').click();document.querySelector('#scan').click()")
                until(f"!document.querySelector('#importButton').disabled && !!document.querySelector('{shoot}')")
                assert not window.evaluate_js("document.querySelector('#charts').hidden")
                window.evaluate_js(f"document.querySelector('#closeImport').click();document.querySelector('{shoot}').click()")
                assert window.evaluate_js("!document.querySelector('#gallery').open && document.documentElement.scrollHeight<=innerHeight+1")
                if engine=="edgechromium":
                    windowed_height=window.evaluate_js("innerHeight")
                    window.toggle_fullscreen()
                    until("Math.abs(innerHeight-screen.height)<=2 && document.documentElement.scrollHeight<=innerHeight+1 && document.documentElement.scrollWidth<=innerWidth+1")
                    window.toggle_fullscreen()
                    until(f"innerHeight==={windowed_height}")
                if window.evaluate_js("!!document.querySelector('.shoot')"):
                    window.evaluate_js("""const b=document.querySelector('.shoot'),r=b.getBoundingClientRect();
                        b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+30}));""")
                    until("document.querySelector('.browse-photo img')?.naturalWidth>0")
                    assert window.evaluate_js("""const photo=document.querySelector('.browse-photo').getBoundingClientRect(),
                        pane=document.querySelector('#timeline').getBoundingClientRect();
                        photo.top>=pane.top && photo.bottom<=pane.bottom && document.querySelector('#chartTip').hidden &&
                        !!document.querySelector('#captureGuides:not([hidden]) .capture-stamp').textContent""")
                    until("""const b=document.querySelector('.hover-lens'),r=b.getBoundingClientRect();
                        document.elementFromPoint(r.left+r.width/2,r.bottom+3)?.closest('.shoot')===b &&
                        document.querySelector('.browse-contour .shoot-heading').getBoundingClientRect().bottom<=
                        document.querySelector('.browse-photo[data-primary]').getBoundingClientRect().top""")
                    window.evaluate_js("""const b=document.querySelector('.shoot'),r=b.getBoundingClientRect(); b.focus();
                        b.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+30}));""")
                    until("document.querySelector('#filmstrip').open && document.querySelector('#stripTrack img')?.naturalWidth>0")
                    assert window.evaluate_js("""const button=document.querySelector('#stripSplitMode');
                        button.disabled && button.getBoundingClientRect().height>0 &&
                        document.querySelector('#stripHint').textContent.includes('two files')""")
                    assert window.evaluate_js("""document.querySelector('#closeStrip').click();
                        matchMedia('(prefers-reduced-motion: reduce)').matches ||
                        document.querySelector('#filmstrip').getAnimations().some(a=>a.effect.getKeyframes().at(-1).transform.includes('scale'))""")
                    until("!document.querySelector('#filmstrip').open && document.activeElement.matches('.shoot')")
                window.evaluate_js("document.querySelector('#gallery').open=true")
                until("document.querySelector('#files img')?.naturalWidth>0")
                def wait_for_cancel(*_, **kwargs):
                    activity = kwargs["activity"]
                    activity.add(0,"bytes",8_000_000)
                    activity.add(1,"written",4_000_000)
                    api._progress("Copying and verifying 50% · File 1 of 1 · capture.jpg", 1, 2)
                    if not api._cancel.wait(10):
                        raise TimeoutError("Cancel import did not reach the worker")
                    api._check_cancel()
                with patch.object(module, "ingest", wait_for_cancel):
                    window.evaluate_js("document.querySelector('#openImport').click();document.querySelector('#importButton').click()")
                    until("document.querySelector('#cancelScan').textContent==='Cancel import' && document.querySelector('#scanMeter').value===50")
                    assert window.evaluate_js("""const rates=document.querySelector('#scanRates');
                        rates.offsetWidth>0 && rates.textContent===document.querySelector('#workspaceRates').textContent &&
                        rates.textContent.includes('Read ') && rates.textContent.includes('Write ') &&
                        document.querySelector('#scanMessage').textContent.includes('50%')""")
                    assert window.evaluate_js("document.activeElement.id==='cancelScan' && getComputedStyle(document.activeElement).borderTopColor==='rgb(172, 56, 56)'")
                    until("document.querySelector('#importDialog #writeBars')?.getAttribute('d')?.length>0")
                    assert window.evaluate_js("""const panel=document.querySelector('#copyStats');
                        panel.open && panel.offsetWidth>0 && panel.scrollWidth<=panel.clientWidth+1 &&
                        document.querySelector('#writeValue').textContent.includes('MB/s')""")
                    window.evaluate_js("document.querySelector('#cancelScan').click()")
                    until("document.querySelector('#importDialog').open && document.querySelector('#scanMessage').textContent.includes('Import cancelled')")
                    assert window.evaluate_js("document.querySelector('#transferDetails').hidden && !document.querySelector('#workspaceRates').textContent")
                window.evaluate_js("document.querySelector('#scan').click()")
                until("!document.querySelector('#importButton').disabled")
                window.evaluate_js("document.querySelector('#importButton').click()")
                until("document.querySelector('#scanMessage').textContent==='1 file verified.'")
                assert window.evaluate_js("!document.querySelector('#importDialog').open && !document.querySelector('#charts').hidden")
                assert next(library.rglob('capture.jpg')).read_bytes()==photo.read_bytes()
                until("document.querySelector('#diagnostics #copyStats')?.offsetWidth>0")
                assert json.loads((root/"logs"/"last-import.jsonl").read_text().splitlines()[-1])["final"]
                # Losing WebGL availability leaves the file controls reachable.
                window.evaluate_js("""const original=HTMLCanvasElement.prototype.getContext;
                    HTMLCanvasElement.prototype.getContext=function(type,...args){
                      return type==='webgl2'?null:original.call(this,type,...args);};
                    document.querySelector('#openImport').click();document.querySelector('#scan').click();""")
                until("document.querySelector('#report').textContent.includes('need WebGL 2')")
                until("""document.querySelector('#scanMessage').textContent.startsWith('Scan complete') &&
                    !document.querySelector('#closeImport').hidden && !!document.querySelector('.fallback-shoot')""")
                window.evaluate_js("document.querySelector('#closeImport').click();document.querySelector('.fallback-shoot').click()")
                until("document.querySelector('#files img')?.naturalWidth>0")
                window.evaluate_js("document.querySelector('#openImport').click();document.querySelector('#settingsButton').click()")
                until("!document.querySelector('#restartUpdates').disabled")
                window.evaluate_js("setTimeout(()=>document.querySelector('#restartUpdates').click(),0);true")
                deadline=time.monotonic()+5
                while not api._restart_requested and time.monotonic()<deadline: time.sleep(.05)
                assert api._restart_requested, "The restart control did not reach the updater"
            except Exception as error:
                failures.append(error)
            finally:
                if not api._restart_requested: window.destroy()
        with patch.object(module, "report_folder", return_value=root/"logs"), patch("comparison_cache.cache_file",return_value=root/"cache.db"), \
                patch("updates.stage",return_value=("v99",root/"fixture","test digest")):
            webview.start(exercise,gui=engine)
        with patch.object(updates,"_install") as launch:
            updates.install_on_quit(restart=api._restart_requested)
            if not failures: launch.assert_called_once_with(True)
        if failures: raise failures[0]
        if sys.stdout:
            print("Installed renderer closed and updater handoff verified.",flush=True)


def run_smoke(api_type, create_window, engine):
    import webview
    failures = []
    with tempfile.TemporaryDirectory(prefix="card-desk-smoke-") as temp:
        root = Path(temp)
        source, dest = root / "Card", root / "Library"
        dest.mkdir()
        for n in range(4):
            (source / "DCIM" / str(n)).mkdir(parents=True)
        with io.BytesIO() as data:
            Image.new("RGB", (64, 48), "#177568").save(data, "JPEG")
            jpeg = data.getvalue()
        with io.BytesIO() as data:
            Image.new("RGB",(48,72),"#517489").save(data,"JPEG")
            portrait = data.getvalue()
        with io.BytesIO() as data:
            exif=Image.Exif()
            exif[272]="Fixture camera"
            Image.new("RGB",(64,48),"#177568").save(data,"JPEG",exif=exif)
            tagged=data.getvalue()
        for n in range(1200):
            ext = ".arw" if n in (99,100) else ".mp4" if n==102 else ".jpg"
            # Two photos straddle the middle of a video-heavy shoot by one second.
            if 600<=n<800 and n not in (699,700):
                ext=".mp4"
            path = source / "DCIM" / str(n % 4) / f"{n:04}{ext}"
            content = b"RAW preview\0"+jpeg if ext==".arw" else b"video fixture" if ext==".mp4" else portrait if n%3==1 else jpeg
            if n==0: content=tagged
            path.write_bytes(content + n.to_bytes(4, "big"))
            stamp = 1767261600 + (n // 200) * 86400 + (n % 200) * 30
            if n in (699,700):
                stamp=1767261600+3*86400+2985+(n-699.5)
            if 300 <= n < 400:
                stamp += 7200
            os.utime(path, (stamp, stamp))
        staged = dest / "Earlier shoot"
        staged.mkdir(parents=True)
        shutil.copyfile(path, staged / path.name)
        (staged / "library-only.txt").write_text("Existing file")
        (source / "DCIM/0/notes.txt").write_text("Unsupported source file")
        api = api_type(Preferences(source=str(source), destination=str(dest)))
        # Exercise the standalone benchmark fixture inside the embedded renderer.
        module = sys.modules[api_type.__module__]
        benchmark_page = module.desktop_page().replace('<section id="charts" data-workspace>', '<section id="charts">')
        with patch.object(module, "desktop_page", return_value=benchmark_page):
            window = create_window(api)

        def test():
            js = window.evaluate_js

            def protocol(method, **params):
                from System import Action
                view = window.native.webview
                jobs = []
                def send():
                    jobs.append(view.CoreWebView2.CallDevToolsProtocolMethodAsync(method,json.dumps(params)))
                view.Invoke(Action(send))
                return json.loads(jobs[0].GetAwaiter().GetResult())

            def until(expression, timeout=30):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    value = js(expression)
                    if value:
                        return value
                    time.sleep(.05)
                raise AssertionError(f"{expression} timed out. {js('document.body.innerText.slice(0, 1500)')}")

            try:
                until("document.querySelector('#scan')?.disabled === false && !!document.querySelector('.shoot')")
                assert js("document.querySelector('#hoverStats').hidden && !document.querySelector('#charts #measure')")
                js("document.querySelector('#settingsButton').click()")
                until("document.querySelector('#settingsDialog').open")
                js("document.querySelector('#settingsForm').dispatchEvent(new KeyboardEvent('keydown',{key:'h',altKey:true,bubbles:true}))")
                assert js("document.activeElement.name==='hover_timing' && document.activeElement.checked")
                js("document.querySelector('#settingsForm').requestSubmit()")
                until("document.querySelector('#hoverStats #measure').getBoundingClientRect().width > 0")
                saved_preferences = Preferences.load()
                assert saved_preferences.hover_timing
                js("document.querySelector('#measure').click()")
                time.sleep(2)  # Keep bridge polling out of the high-refresh timing pass.
                stats = json.loads(until("document.querySelector('#report').dataset.result"))
                assert stats["readback"]["n"] == 60 and stats["interval"]["n"] == 180
                print("Embedded sample:", json.dumps(stats), flush=True)
                if engine=="edgechromium":
                    nodes=protocol("Accessibility.getFullAXTree")["nodes"]
                    names={n.get("name",{}).get("value") for n in nodes if not n["ignored"]}
                    assert {"Import…","Folder connections","Capture timeline"}<=names, names
                    assert "Scan folders" not in names
                    js("document.querySelector('#openImport').focus();document.dispatchEvent(new KeyboardEvent('keydown',{key:'i',altKey:true}))")
                    until("document.querySelector('#importDialog').open && document.activeElement.id==='source'")
                    nodes=protocol("Accessibility.getFullAXTree")["nodes"]
                    assert any(n.get("name",{}).get("value")=="Scan folders" and not n["ignored"] for n in nodes)
                    protocol("Input.dispatchKeyEvent",type="keyDown",key="Escape",windowsVirtualKeyCode=27)
                    protocol("Input.dispatchKeyEvent",type="keyUp",key="Escape",windowsVirtualKeyCode=27)
                    until("!document.querySelector('#importDialog').open && document.activeElement.id==='openImport'")
                    assert any(n["role"]["value"]=="status" and any(
                        p["name"]=="live" and p["value"]["value"]=="polite" for p in n.get("properties",[])
                    ) for n in nodes)
                    protocol("Emulation.setEmulatedMedia",features=[dict(name="prefers-reduced-motion",value="reduce")])
                    until("matchMedia('(prefers-reduced-motion:reduce)').matches")
                    protocol("Emulation.setEmulatedMedia",features=[])
                    from System import Action
                    view=window.native.webview
                    original_zoom=[]
                    view.Invoke(Action(lambda:original_zoom.append(view.ZoomFactor)))
                    baseline=js("devicePixelRatio")
                    for scale in (1,1.5):
                        view.Invoke(Action(lambda:setattr(view,"ZoomFactor",original_zoom[0]*scale/baseline)))
                        until(f"Math.abs(devicePixelRatio-{scale})<.01 && Math.abs(document.querySelector('#scene').width - document.querySelector('#stage').getBoundingClientRect().width*devicePixelRatio)<=1")
                        js("document.querySelector('#measure').click()")
                        time.sleep(2)
                        measured=json.loads(until("document.querySelector('#report').dataset.result"))
                        assert measured["width"]==js("document.querySelector('#scene').width")
                        print(f"Embedded sample at {scale*100:.0f}%:",json.dumps(measured),flush=True)
                    view.Invoke(Action(lambda:setattr(view,"ZoomFactor",original_zoom[0])))
                js("""const map=document.querySelector('#map'),r=map.getBoundingClientRect();
                    window.originalMapHeight=map.scrollHeight;
                    for (const [type,scale] of [['gesturestart',1],['gesturechange',1.5],['gestureend',1.5]]) {
                      const e=new MouseEvent(type,{bubbles:true,cancelable:true,clientX:r.left+60,clientY:r.top+60});
                      Object.defineProperty(e,'scale',{value:scale});map.dispatchEvent(e);
                    }""")
                until("document.querySelector('#map').scrollHeight>originalMapHeight")
                js("document.querySelector('#mapReset').click()")
                # Read the rendered pixels on three parallel ribbons. The middle
                # ribbon is already found. Selecting it should dim both copy streams.
                scene=dict(start="2026-12-05T00:00:00",seconds=60,captures=3,shoots=[],ends=[],
                           folders={side:[dict(name=side,summary="3 files",height=96)]
                                    for side in ("source","destination")},
                           routes=[dict(src=0,dst=0,kind=kind,files=1,color=color,left=i*32,right=i*32,lh=32,rh=32)
                                   for i,(kind,color) in enumerate((("copy","#177568"),("found","#afb8be"),("copy","#426bb2")))])
                js(f"window.flowScene={json.dumps(scene)};document.dispatchEvent(new CustomEvent('carddesk-scene',{{detail:{{scene:flowScene}}}}))")
                until("document.querySelectorAll('.route-count:not([hidden])').length===3")
                for row,label in enumerate(("1 to copy","1 already found")):
                    text = js(f"""const m=document.querySelector('#map'),r=m.getBoundingClientRect();
                        m.dispatchEvent(new PointerEvent('pointermove',{{bubbles:true,
                            clientX:r.left+m.clientWidth/2,clientY:r.top+45+{row}*32}}));
                        document.querySelector('#chartTip:not([hidden])')?.textContent""")
                    assert text == f"source → destination · {label}",text
                js("document.querySelector('#map').dispatchEvent(new PointerEvent('pointerleave'))")
                assert js("document.querySelector('#chartTip').hidden")
                time.sleep(.2)  # Let the hover fade finish before sampling idle pixels.
                js("""window.readFlow=()=>{
                    const map=document.querySelector('#map'),canvas=document.querySelector('#scene');
                    const gl=canvas.getContext('webgl2'),r=map.getBoundingClientRect(),s=canvas.getBoundingClientRect();
                    const scale=devicePixelRatio,x=Math.ceil((r.left-s.left+map.clientLeft+8)*scale);
                    const width=Math.floor((map.clientWidth-16)*scale),height=Math.floor(28*scale);
                    const previous=[],delta=[0,0,0];
                    let coverage=0;
                    window.flowDelta=null;
                    function sample() {
                      map.dispatchEvent(new Event('scroll'));
                      requestAnimationFrame(()=>{
                        for (let i=0;i<3;i++) {
                          const y=canvas.height-Math.round((r.top-s.top+map.clientTop+31+i*32)*scale)-height;
                          const rgba=new Uint8Array(4*width*height);
                          gl.readPixels(x,y,width,height,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
                          if (previous[i]) for(let j=0;j<rgba.length;j+=4)
                            delta[i]=Math.max(delta[i],Math.abs(previous[i][j]-rgba[j]));
                          if (i===0) {
                            // Along each diagonal this straight ribbon has one background
                            // color. Count pixels lit by specks above its stripe pattern.
                            const base=new Uint8Array(width+height).fill(255);
                            for (let y=0;y<height;y++) for (let x=0;x<width;x++) {
                              const d=x-y+height;
                              base[d]=Math.min(base[d],rgba[4*(y*width+x)]);
                            }
                            for (let y=0;y<height;y++) for (let x=0;x<width;x++)
                              if (rgba[4*(y*width+x)]>base[x-y+height]+5) coverage++;
                          }
                          previous[i]=rgba;
                        }
                        if (count--) setTimeout(sample,120);
                        else {window.flowCoverage=coverage/4;window.flowDelta=delta;}
                      });
                    }
                    let count=3;sample();
                };window.readFlow()""")
                bright = until("window.flowDelta")
                idle_coverage = js("window.flowCoverage")
                js("""const m=document.querySelector('#map'),r=m.getBoundingClientRect();
                    m.dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,clientX:r.left+60,clientY:r.top+75}));""")
                time.sleep(.18)
                js("window.readFlow()")
                dim = until("window.flowDelta")
                if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
                    assert bright==dim==[0,0,0],(bright,dim)
                else:
                    assert bright[1]==dim[1]==0 and all(0<dim[i]<bright[i]*.5 for i in (0,2)),(bright,dim)
                    # Switch from hovering the first copy to selecting the last, then
                    # clear both. Measure the phase driving each ribbon's point sprites.
                    js("""window.atBand=(kind,i)=>{
                        const m=document.querySelector('#map'),r=m.getBoundingClientRect();
                        const args={detail:1,bubbles:true,clientX:r.left+60,clientY:r.top+45+i*32};
                        m.dispatchEvent(kind==='click'?new MouseEvent(kind,args):new PointerEvent(kind,args));
                    };window.atBand('pointermove',0)""")
                    def phase_ratio(expected):
                        until(f"Math.abs(flowScene.routes[0].flowSpeed/flowScene.routes[2].flowSpeed-{expected})<{expected}*.06")
                        phases = "[flowScene.routes[0].flowPhase,flowScene.routes[2].flowPhase]"
                        a,b = js(phases)
                        time.sleep(.15)
                        c,d = js(phases)
                        ratio = (c-a)/(d-b)
                        assert abs(ratio-expected)<expected*.08,(ratio,expected)
                        return ratio
                    hover = phase_ratio(10)
                    js("window.readFlow()")
                    until("window.flowDelta")
                    density = js("window.flowCoverage")/idle_coverage
                    # Some spots overlap on screen, especially in the denser stream.
                    assert 1.5 < density < 2.5,density
                    print(f"Focused/idle particle coverage {density:.2f}x",flush=True)
                    js("""window.atBand('click',2);
                        document.querySelector('#map').dispatchEvent(new PointerEvent('pointerleave'));""")
                    selected = phase_ratio(.1)
                    js("document.querySelector('#map').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                    cleared = phase_ratio(1)
                    print(f"Upper/lower copy travel ratio on hover {hover:.2f}, selection {selected:.2f}, cleared {cleared:.2f}",flush=True)
                print("Ribbon motion (two copy bands around one found band), full and dim:",bright,dim,flush=True)
                # Simulate a completed copy band disappearing before the selected
                # band. The surviving particles and the gray band must not blink.
                js("""const m=document.querySelector('#map'),r=m.getBoundingClientRect();
                    m.dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,clientX:r.left+60,clientY:r.top+109}));
                    m.dispatchEvent(new PointerEvent('pointerleave'));""")
                time.sleep(.3)
                js(f"window.progressScene={json.dumps(scene)}")
                js("""const next=progressScene,old=flowScene.routes[2];
                    next.routes=[next.routes[2],next.routes[1]];
                    const m=document.querySelector('#map'),c=document.querySelector('#scene'),gl=c.getContext('webgl2');
                    const r=m.getBoundingClientRect(),v=c.getBoundingClientRect();
                    function gray(){
                      const p=new Uint8Array(4);
                      gl.readPixels((r.left+60-v.left)*devicePixelRatio,
                        c.height-(r.top+77-v.top)*devicePixelRatio,1,1,gl.RGBA,gl.UNSIGNED_BYTE,p);
                      return p[0];
                    }
                    m.dispatchEvent(new Event('scroll'));
                    requestAnimationFrame(()=>{
                      const before=gray();
                      document.dispatchEvent(new CustomEvent('carddesk-scene',{detail:{edit:true,scene:next,
                        selection:'route-0',importRemap:{'route-2':'route-0','route-1':'route-1'}}}));
                      const same=['flowPhase','flowSpeed','flowSeed'].every(k=>old[k]===next.routes[0][k]);
                      requestAnimationFrame(()=>{window.importFrame=[before,gray(),same];});
                    });""")
                before,after,same=until("window.importFrame")
                assert same and before==after and before>180,(before,after,same)
                print("Import refresh preserved particle motion and gray level",before,flush=True)
                # Two differently coloured bands cross at the midpoint. Select the
                # rear band at the left end and sample the front band at the crossing.
                js("""window.crossScene={...flowScene,routes:[
                    {src:0,dst:0,kind:'found',files:1,color:'#ff0000',left:0,right:32,lh:32,rh:32},
                    {src:0,dst:0,kind:'found',files:1,color:'#0000ff',left:32,right:0,lh:32,rh:32}]};
                    document.dispatchEvent(new CustomEvent('carddesk-scene',{detail:{scene:crossScene}}));
                    window.crossPixel=()=>{
                      const m=document.querySelector('#map'),c=document.querySelector('#scene'),g=c.getContext('webgl2');
                      const r=m.getBoundingClientRect(),v=c.getBoundingClientRect(),p=new Uint8Array(4);
                      m.dispatchEvent(new Event('scroll'));
                      requestAnimationFrame(()=>{g.readPixels((r.left+m.clientLeft+m.clientWidth*.5-v.left)*devicePixelRatio,
                        c.height-(r.top+m.clientTop+61-v.top)*devicePixelRatio,1,1,g.RGBA,g.UNSIGNED_BYTE,p);
                        window.crossColor=[...p];});
                    };crossPixel()""")
                before=until("window.crossColor")
                js("""const m=document.querySelector('#map'),r=m.getBoundingClientRect();
                    m.dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,clientX:r.left+70,clientY:r.top+45}));
                    window.crossColor=null;setTimeout(crossPixel,250);""")
                after=until("window.crossColor")
                assert before[2]>before[0] and after[0]>after[2],(before,after)
                from timeline_navigation import ruler
                first=datetime(2026,11,1,1,59,53,tzinfo=timezone.utc)
                for duration in (12,86400,86400*1100):
                    sample=dict(start=first.isoformat(),seconds=duration,captures=2,shoots=[],ends=[],routes=[],
                                folders={"source":[dict(name="Card",summary="2 files",height=12)],"destination":[]})
                    js(f"document.dispatchEvent(new CustomEvent('carddesk-scene',{{detail:{{scene:{json.dumps(sample)}}}}}))")
                    width=js("document.querySelector('#timeline').clientWidth")
                    actual=js("[...document.querySelectorAll('#times time')].map(t=>Date.parse(t.dateTime)/1000)")
                    ticks=ruler(first.replace(tzinfo=None),duration,width,first.replace(tzinfo=None),False)
                    expected=[round(first.timestamp()+frac*duration) for frac,_ in ticks]
                    assert len(actual)>=2 and all(t in expected for t in actual),(actual,expected)
                js("""
                    document.querySelector('#gallery').open=true;
                    window.earlyPhotos = false;
                    const obs = new MutationObserver(() => {
                      if (document.querySelector('#files img') && document.querySelector('#scan').disabled)
                        window.earlyPhotos = true;
                    });
                    obs.observe(document.querySelector('#files'), {subtree:true, childList:true});
                    let selectedFirst = false;
                    window.scanFrames = [];
                    let previousFrame;
                    function sweep() {
                      const now = performance.now();
                      if (previousFrame !== undefined) window.scanFrames.push(now - previousFrame);
                      previousFrame = now;
                      const map = document.querySelector('#map');
                      const box = map.getBoundingClientRect();
                      map.dispatchEvent(new PointerEvent('pointermove', {bubbles:true,
                        clientX:box.left + box.width*.18, clientY:box.top + 1 + window.scanFrames.length*9 % (box.height-2)}));
                      if (document.querySelector('#scan').disabled) requestAnimationFrame(sweep);
                    }
                    document.addEventListener('carddesk-scene', () => {
                      const b = document.querySelector('.source');
                      if (b && !selectedFirst) { selectedFirst = true; b.click(); requestAnimationFrame(sweep); }
                    });
                    document.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', ctrlKey:true}));
                """)
                until("document.querySelector('#scanMessage').textContent.startsWith('Scan complete')")
                js("document.querySelector('#closeImport').click()")
                until("document.querySelector('#files img')?.naturalWidth")
                assert "1,199 to copy" in js("document.querySelector('#scanMessage').textContent")
                assert js("document.querySelector('.source').getAttribute('aria-pressed')") == "true"
                intervals = sorted(js("window.scanFrames"))
                if intervals:
                    print(f"Scan and thumbnail frame intervals ({len(intervals)} samples): "
                          f"median {statistics.median(intervals):.2f} ms, "
                          f"p95 {intervals[(95*len(intervals)-1)//100]:.2f} ms", flush=True)
                js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight',altKey:true}))")
                until("document.querySelector('#pageCount').textContent.startsWith('2 /')")
                js("""
                    const t = document.querySelector('#timeline');
                    t.focus();
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
                """)
                until("document.querySelector('.shoot[aria-pressed=true]') && document.querySelector('#files img')?.naturalWidth")
                assert js("!document.querySelector('#previousFile,#nextFile')")
                js("""document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',
                    {key:'ArrowRight',altKey:true,bubbles:true}));""")
                until("document.querySelector('#status').textContent.includes('0001.jpg')")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'f',bubbles:true}))")
                until("document.querySelector('#filmstrip').open && document.querySelector('#stripCount').textContent.includes('0001.jpg')")
                js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'End',bubbles:true}))")
                until("document.querySelector('#stripScrub').ariaValueNow===document.querySelector('#stripScrub').ariaValueMax")
                assert js("document.querySelectorAll('#stripTrack figure').length<=5")
                if engine=="edgechromium":
                    until("document.querySelector('#filmstrip').getAnimations().length===0")
                    x,y,w=js("""const r=document.querySelector('#stripScrub').getBoundingClientRect();
                        [r.left,r.top+r.height/2,r.width]""")
                    protocol("Input.dispatchMouseEvent",type="mousePressed",x=x+w-8,y=y,button="left",buttons=1,clickCount=1)
                    protocol("Input.dispatchMouseEvent",type="mouseMoved",x=x+w/2,y=y,buttons=1)
                    protocol("Input.dispatchMouseEvent",type="mouseReleased",x=x+w/2,y=y,button="left",clickCount=1)
                    assert js("Math.abs(document.querySelector('#stripScrub').ariaValueNow/document.querySelector('#stripScrub').ariaValueMax-.5)<.03")
                js("""const slider=document.querySelector('#stripScrub');
                    for (const key of ['Home','ArrowRight','ArrowRight','ArrowRight']) slider.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
                    document.querySelector('#stripViewport').dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true}));""")
                assert js("document.querySelector('#stripScrub').ariaValueNow==='4' && document.querySelector('#stripViewport').scrollLeft===0")
                until("document.querySelector('#stripMini img')?.naturalWidth>0")
                js("document.querySelector('#stripScrub').focus();document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'s',bubbles:true}))")
                until("document.querySelector('#stripTrack').hasAttribute('data-split')")
                js("document.querySelector('#stripViewport').dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true}))")
                assert js("document.querySelector('#stripScrub').ariaValueNow==='5'")
                js("document.querySelector('#stripCancel').click()")
                assert js("document.querySelector('#stripScrub').ariaValueNow==='4' && !document.querySelector('#stripTrack').hasAttribute('data-split')")
                if engine=="edgechromium":
                    js("document.querySelector('#stripSplitMode').click()")
                    protocol("Input.dispatchKeyEvent",type="keyDown",key="Escape",windowsVirtualKeyCode=27)
                    protocol("Input.dispatchKeyEvent",type="keyUp",key="Escape",windowsVirtualKeyCode=27)
                    until("document.querySelector('#filmstrip').open && document.querySelector('#stripCancel').hidden")
                initial_shoots=js("document.querySelectorAll('.shoot').length")
                js("""document.querySelector('#stripSplitMode').click();
                    document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));""")
                until(f"!document.querySelector('#filmstrip').open && document.querySelectorAll('.shoot').length==={initial_shoots+1}")
                js("document.querySelector('#undo').click()")
                until(f"document.querySelectorAll('.shoot').length==={initial_shoots}")
                js("""window.pickLayer=(id,value)=>{const e=document.getElementById(id);e.value=value;e.dispatchEvent(new Event('change'));};
                    pickLayer('timelineDay',document.querySelector('#timelineDay').options[1].value);
                    pickLayer('timelineLayer','Source folder');""")
                assert js("[...document.querySelectorAll('.layer-row')].every(b=>b.textContent.includes('50 files')) && document.querySelectorAll('.layer-row').length===4")
                js("""const t=document.querySelector('#timeline'),divider=document.querySelector('#paneDivider');
                    for (let i=0;i<10;i++) divider.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}));
                    t.focus();t.scrollTop=0;
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'PageDown',bubbles:true}));""")
                until("document.querySelector('#timeline').scrollTop>0")
                js("""const t=document.querySelector('#timeline');
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'PageUp',bubbles:true}));
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                    window.beforePan=document.querySelector('#timeScroll').scrollLeft;
                    t.dispatchEvent(new WheelEvent('wheel',{deltaX:60,deltaY:20,bubbles:true,cancelable:true}));""")
                until("document.querySelector('#timeScroll').scrollLeft>beforePan && document.querySelector('#timeline').scrollTop>0")
                js("""const divider=document.querySelector('#paneDivider');
                    for (let i=0;i<5;i++) divider.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',bubbles:true}));""")
                js("pickLayer('timelineLayer','File type')")
                assert js("[...document.querySelectorAll('.layer-row')].some(b=>b.textContent.startsWith('MP4'))")
                js("pickLayer('timelineLayer','Camera')")
                assert js("[...document.querySelectorAll('.layer-row')].map(b=>b.textContent).sort().join('|')==='Fixture camera · 1 file|Unknown · 199 files'")
                js("pickLayer('timelineDay','All dates');pickLayer('timelineLayer','All shoots')")
                print("Thumbnail visible during scan:", js("window.earlyPhotos"), flush=True)
                js("""
                    const timeline = document.querySelector('#timeline');
                    window.originalTimes = document.querySelector('#times').innerText;
                    timeline.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                """)
                until("document.querySelector('#times').innerText !== window.originalTimes")
                assert js("document.querySelector('#tickFoot path').getAttribute('d').includes('v8')")
                js("""const b=document.querySelector('#timeScroll'); b.scrollLeft=b.scrollWidth;""")
                until("document.querySelector('#timeScroll').getAttribute('aria-valuenow')==='100'")
                js("""document.querySelector('#timeScroll').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true}));""")
                until("document.querySelector('#timeScroll').getAttribute('aria-valuenow')==='0'")
                js("""
                    const map = document.querySelector('#map');
                    const bands = document.querySelector('#folders');
                    window.originalHeight = bands.offsetHeight;
                    map.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                """)
                until("document.querySelector('#folders').offsetHeight > window.originalHeight")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                until("!document.querySelector('#files li')")
                def web_input(method, **params):
                    protocol("Input."+method, **params)

                def real_key(key,code,alt=False):
                    if engine!="edgechromium":
                        js(f"""const target=document.activeElement, key={json.dumps(key)};
                            const event=new KeyboardEvent('keydown',{{key,bubbles:true,cancelable:true,altKey:{json.dumps(alt)}}});
                            if (target.dispatchEvent(event) && target.closest('#renameForm')) {{
                              if (key==='Enter') target.form.requestSubmit();
                              if (key==='Escape') document.querySelector('#renameDialog').close();
                            }}""")
                        return
                    for kind in ("keyDown","keyUp"):
                        web_input("dispatchKeyEvent",type=kind,key=key,code=("Key"+key.upper() if alt else key),
                                  windowsVirtualKeyCode=code,nativeVirtualKeyCode=code,modifiers=int(alt),
                                  text="\r" if key=="Enter" and kind=="keyDown" else "")

                def real_click(selector):
                    if engine!="edgechromium":
                        js(f"const b=document.querySelector({json.dumps(selector)}); b.focus(); b.click()")
                        return
                    x,y=js(f"""const b=document.querySelector({json.dumps(selector)}); b.scrollIntoView({{block:'nearest'}});
                        const r=b.getBoundingClientRect(); [r.x+r.width/2,r.y+r.height/2]""")
                    for kind in ("mousePressed","mouseReleased"):
                        web_input("dispatchMouseEvent",type=kind,x=x,y=y,button="left",clickCount=1)

                def menu(selector, keyboard=False):
                    js(f"""const target=document.querySelector({json.dumps(selector)});
                        target.focus();
                        const box=target.getBoundingClientRect();
                        target.dispatchEvent({("new KeyboardEvent('keydown',{key:'F10',shiftKey:true,bubbles:true})" if keyboard else "new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:box.left+box.width*.6,clientY:box.top+8})")});""")
                    until("!document.querySelector('#reviewMenu').hidden")

                def action(label):
                    js(f"""const b=[...document.querySelectorAll('#reviewMenu button')].find(b=>b.textContent==={json.dumps(label)});
                        if (!b || b.disabled) throw Error('Missing action'); b.click();""")

                until("document.querySelector('.film-photo img')?.naturalWidth")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#times').innerText===window.originalTimes && document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                if engine=="edgechromium":
                    found=next(i for i,s in enumerate(api._review.scene["shoots"]) if s["found"])
                    x,y=js(f"""window.foundButton=document.querySelector('.shoot[data-key="shoot-{found}"]');
                        foundButton.scrollIntoView({{block:'nearest'}});
                        const r=foundButton.getBoundingClientRect(); [r.left+r.width/2,r.top+r.height/2]""")
                    web_input("dispatchMouseEvent",type="mouseMoved",x=x,y=y)
                    until("""foundButton.classList.contains('hover-lens') &&
                        document.querySelector('.browse-photo[data-primary] img')?.naturalWidth &&
                        document.querySelector('.browse-photo[data-primary]').getBoundingClientRect().height>foundButton.clientHeight""")
                    web_input("dispatchMouseEvent",type="mouseMoved",x=4,y=4)
                    until("!document.querySelector('.hover-lens')")
                    js("document.querySelector('#timeline').scrollTop=0")
                widths=js("[...document.querySelectorAll('.shoot:not([hidden])')].map(b=>b.clientWidth)")
                assert min(widths)>=123,widths
                assert js("""[...document.querySelectorAll('.shoot-content .film-photo')].every(t=>{
                    const p=t.parentElement.getBoundingClientRect(),r=t.getBoundingClientRect();
                    return Math.abs((r.top-p.top)-(p.bottom-r.bottom))<2;})""")
                js("document.querySelector('#expandMap').click()")
                until("!document.querySelector('#timeline').offsetHeight && document.querySelector('#map').clientHeight>innerHeight/2")
                js("""const m=document.querySelector('#map'); m.focus();
                    m.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))""")
                until("document.activeElement.id==='expandMap' && document.querySelector('#timeline').offsetHeight")
                js("""const t=document.querySelector('#timeline'); t.focus();
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',shiftKey:true,bubbles:true}))""")
                until("!document.querySelector('#map').offsetHeight && document.querySelector('#expandTimeline').textContent==='Restore'")
                js("document.querySelector('#expandTimeline').click()")
                js("""const t=document.querySelector('#timeline'); t.focus();
                    for (let i=0;i<3;i++) t.dispatchEvent(new KeyboardEvent('keydown',{key:'[',altKey:true,bubbles:true}))""")
                until("document.querySelector('#rowScale').value==='.4' && !document.querySelector('.film-photo') && document.querySelector('#timeline.compact')")
                js("""const t=document.querySelector('#timeline');
                    for (let i=0;i<3;i++) t.dispatchEvent(new KeyboardEvent('keydown',{key:']',altKey:true,bubbles:true}))""")
                until("document.querySelector('#rowScale').value==='1' && document.querySelector('.film-photo')")
                # Frame an actual RAW capture. Overview representatives depend on the window width.
                shoot = api._review.scene["shoots"][0]
                raw_time = next(t for name,t in zip(shoot["names"],shoot["times"]) if name.endswith(".arw"))
                js("document.addEventListener('carddesk-menu',e=>window.fitRaw=e.detail.fit,{once:true})")
                menu(".shoot",keyboard=True)
                js("document.querySelector('#reviewMenu').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                js(f"window.fitRaw([{raw_time-2},{raw_time+2}])")
                until("document.querySelector('.film-photo[data-caption$=\".arw\"] img')?.naturalWidth")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                until("""[...document.querySelectorAll('.shoot:not([hidden])')]
                    .filter(b=>b.offsetTop<document.querySelector('#timeline').clientHeight)
                    .every(b=>b.querySelector('.film-photo img')?.naturalWidth || b.querySelector('.film-photo.unavailable'))""")
                frames=js("""[...document.querySelectorAll('.shoot:not([hidden])')].filter(b=>b.offsetTop<document.querySelector('#timeline').clientHeight)
                    .map(b=>[b.clientWidth,...[...b.querySelectorAll('.film-photo img')].filter(i=>i.naturalWidth).map(i=>{
                      const r=i.parentNode.getBoundingClientRect();return [r.width,r.height,i.naturalWidth/i.naturalHeight]})])""")
                assert any(len(shoot)>1 for shoot in frames),frames
                assert all(abs(w-r*h)<1 for _,*tiles in frames for w,h,r in tiles),frames
                assert js("!document.querySelector('#showPhotos,#elapsed')")
                crowded='.shoot[data-key="shoot-3"]'
                # Frame the two fixture images by capture time. The center of a padded
                # shoot button can be minutes away from them at overview zoom.
                cluster=api._review.scene["shoots"][3]
                pair_times=[t for t,name in zip(cluster['times'],cluster['names']) if name.endswith('.jpg')]
                assert len(pair_times)==2
                js("document.addEventListener('carddesk-menu',e=>window.fitPair=e.detail.fit,{once:true})")
                menu(crowded)
                js("document.querySelector('#reviewMenu').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                video_time=next(t for t,name in zip(cluster["times"],cluster["names"]) if name.endswith(".mp4"))
                js(f"window.fitPair({json.dumps([video_time-2,video_time+2])})")
                until(f"""document.querySelector('{crowded} .film-photo[data-caption$=".mp4"]')?.dataset.fallback.startsWith('MP4')""")
                js(f"window.fitPair({json.dumps([min(pair_times)-2,max(pair_times)+2])})")
                dimensions=until(f"""const tiles=[...document.querySelector('{crowded}').querySelectorAll('.film-photo:not(.focus-photo)')];
                    tiles.length===2 && tiles.every(t=>t.firstChild.naturalWidth) && tiles.map(t=>
                    [t.offsetLeft,t.offsetWidth,t.offsetHeight,t.firstChild.naturalWidth/t.firstChild.naturalHeight])""")
                dimensions.sort(key=lambda frame:frame[0])
                assert all(h>=52 and abs(w-r*h)<1 for _,w,h,r in dimensions),dimensions
                assert dimensions[1][0]-dimensions[0][0]>=(dimensions[0][1]+dimensions[1][1])/2-1,dimensions
                print("Adjacent portrait and landscape frames:",dimensions,flush=True)
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#times').innerText===window.originalTimes && document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                # Short shoots in adjacent lanes can overlap horizontally at overview
                # zoom. A cross-lane merge must leave the earlier shoot in place.
                js("""const t=document.querySelector('#timeline');
                    window.fitNarrow=width=>{
                      t.style.width=width;
                      for (const key of ['+','0']) t.dispatchEvent(new KeyboardEvent('keydown',{key,ctrlKey:true,bubbles:true}));
                    };
                    window.rows=()=>[...document.querySelectorAll('.shoot')].map(b=>b.offsetTop);
                    fitNarrow('600px');""")
                until("document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                rows=js("rows()")
                assert rows[0]==rows[4] and rows[1]!=rows[4],rows
                pane=js("document.querySelector('#timeline').clientHeight")
                for source_index in (1,0):
                    menu(f'.shoot[data-key="shoot-{source_index}"]')
                    action("Merge shoots")
                    until("document.querySelector('#timeline.editing')")
                    js("""const b=document.querySelector('.shoot[data-key="shoot-4"]');
                        b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true}));""")
                    until("document.querySelector('.merge-target')?.dataset.key==='shoot-4'")
                    time.sleep(.23)
                    preview_rows=js("rows()")
                    if source_index==1:
                        assert rows==preview_rows,(rows,preview_rows)
                    else:
                        assert preview_rows[2]!=rows[2] and preview_rows[0]==rows[0] and preview_rows[4]==rows[4],preview_rows
                    assert js("document.querySelector('#timeline').clientHeight")==pane
                    js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                    until("!document.querySelector('.merge-contours path')")
                # Splitting a lower lane keeps both previews on that lane, even
                # when the later half could fit on an earlier one.
                menu('.shoot[data-key="shoot-1"]',keyboard=True)
                action("Split shoot")
                until("document.querySelector('#timeline.editing')")
                js("""window.splitSource=document.querySelector('.shoot[data-key="shoot-1"]');
                    window.hoverCut=f=>{const r=splitSource.getBoundingClientRect();
                      splitSource.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,
                        clientX:r.left+r.width*f,clientY:r.top+r.height/2}));};""")
                for fraction in (.35,.75):
                    js(f"hoverCut({fraction})")
                    until("document.querySelectorAll('.split-piece').length===2")
                    time.sleep(.32)
                    assert js("""[...document.querySelectorAll('.split-piece')].every(b=>
                        !b.hidden && b.offsetTop===splitSource.offsetTop)""")
                    assert js("splitSource.offsetTop")==rows[1]
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                until("!document.querySelector('.split-piece')")
                js("fitNarrow('')")
                until("document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                # A two-hour break in the second shoot. Crossing the empty interval keeps
                # the same two full-size edge previews throughout the selected gap.
                second='.shoot[data-key="shoot-1"]'
                menu(second)
                action("Zoom to selection")
                until(f"document.querySelector('{second}').offsetWidth >= .99*document.querySelector('#timeline').clientWidth")
                menu(second)
                action("Split shoot")
                until("document.querySelector('#timeline.editing')")
                samples=js("""const b=document.querySelector('.shoot[data-key="shoot-1"]'),r=b.getBoundingClientRect();
                    [.38,.5,.62].map(f=>{
                      b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:r.left+r.width*f,clientY:r.top+10}));
                      const pair=[...b.querySelectorAll('.focus-photo.open')];
                      return [pair.map(t=>t.dataset.caption),pair.map(t=>parseFloat(t.style.left)/r.width),
                        pair.map(t=>parseFloat(t.style.height)),document.querySelector('#status').textContent];
                    })""")
                for names, positions, heights, hint in samples:
                    assert names==["0299.jpg","0300.jpg"] and positions[0]<.25 and positions[1]>.75, samples
                    assert hint.startswith("Split between") and " and " in hint, hint
                assert all(min(heights)>61 for _,_,heights,_ in samples), samples
                assert js("""const stamps=[...document.querySelectorAll('#captureGuides:not([hidden]) .capture-stamp:not([hidden])')];
                    stamps.length===2 && stamps[0].textContent.startsWith('Before') && stamps[1].textContent.startsWith('After') &&
                    stamps[0].getBoundingClientRect().right<=stamps[1].getBoundingClientRect().left""")
                js("""window.previewSettled=false;
                    const start=performance.now(), wait=now=>{
                      if(now-start<340) requestAnimationFrame(wait);
                      else requestAnimationFrame(()=>window.previewSettled=true);
                    };requestAnimationFrame(wait);""")
                until("window.previewSettled")
                preview=js("""[...document.querySelectorAll('.split-piece')].map(b=>
                    [b.textContent,b.offsetLeft,b.offsetWidth,b.offsetTop])""")
                assert preview[0][1]+preview[0][2]<preview[1][1]-100, preview
                assert js("document.querySelectorAll('.split-piece.cut-edge').length===2 && !document.querySelector('.split-gap')")
                js("""window.edits=[];new MutationObserver(records=>{
                    if(records.some(r=>[...r.addedNodes].some(n=>n.classList?.contains('edit-motion')))){
                      const first=document.querySelector('.edit-piece');
                      if(first) {
                        const frames=[];edits.push(frames);
                        const sample=()=>{if(first.isConnected){
                          frames.push([first.offsetWidth,first.offsetTop,Number(first.style.opacity)]);requestAnimationFrame(sample);}};
                        sample();
                      }
                    }
                  }).observe(document.querySelector('#timeline'),{childList:true});""")
                js("""const b=document.querySelector('.shoot[data-key="shoot-1"]'),r=b.getBoundingClientRect();
                    b.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1,clientX:r.left+r.width*.5,clientY:r.top+20}));""")
                until("!document.querySelector('.split-piece') && !document.querySelector('#undo').disabled")
                for label,x,width,y in preview:
                    committed=js(f"""const b=[...document.querySelectorAll('.shoot')].find(b=>b.textContent.startsWith({json.dumps(label)}));
                        b && [b.offsetLeft,b.offsetWidth,b.offsetTop]""")
                    assert committed and max(abs(a-b) for a,b in zip(committed,[x,width,y]))<=1,(label,preview,committed)
                reduced=js("matchMedia('(prefers-reduced-motion:reduce)').matches")
                def settled(count):
                    until("!document.querySelector('.edit-motion')")
                    if not reduced:
                        assert js(f"edits.length==={count} && edits.at(-1).some(f=>f[2]>0 && f[2]<1)"),js("edits")

                settled(1)
                js("document.querySelector('#undo').click()")
                until("!document.querySelector('#redo').disabled")
                settled(2)
                if not reduced:
                    assert js("new Set(edits.at(-1).map(f=>f[0])).size>1"),js("edits.at(-1)")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#times').innerText===window.originalTimes && document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                menu(".shoot")
                action("Zoom to selection")
                until("document.querySelector('.shoot').querySelectorAll('.film-photo').length>2")
                time.sleep(.25)  # Let the fit animation settle before zooming off-center.
                js("""const t=document.querySelector('#timeline'),r=t.getBoundingClientRect();
                    t.dispatchEvent(new WheelEvent('wheel',{ctrlKey:true,deltaY:-360,bubbles:true,cancelable:true,
                        clientX:r.left+r.width*.3,clientY:r.top+20}));""")
                until("!document.querySelector('#stage').dataset.scrolling")
                zoomed=js("document.querySelector('#timeScroll').getAttribute('aria-valuetext')")
                menu(".shoot")
                action("Split shoot")
                until("document.querySelector('#timeline.editing')")
                across_tile=js("""const viewport=document.querySelector('#timeline').getBoundingClientRect();
                    const tiles=[...document.querySelector('.shoot').querySelectorAll('.film-photo:not(.focus-photo)')];
                    const tile=tiles.filter(t=>{const r=t.getBoundingClientRect();
                      return r.left>=viewport.left && r.right<=viewport.right;
                    }).sort((a,b)=>b.offsetWidth-a.offsetWidth)[0];
                    const r=tile.getBoundingClientRect(), seen=new Set();
                    for(let x=r.left+1;x<r.right-1;x+=2) {
                      tile.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:x,clientY:r.top+6}));
                      seen.add(document.querySelector('.focus-photo.right').dataset.caption);
                    }
                    seen.size""")
                assert across_tile>=3, across_tile
                # Jump between distant cuts before a paint. Both bounding photos must
                # already occupy their latest target, even with intermediate decodes pending.
                swipe=js("""const b=document.querySelector('.shoot'),r=b.getBoundingClientRect();
                    const move=f=>b.dispatchEvent(new PointerEvent('pointermove',
                        {bubbles:true,clientX:r.left+r.width*f,clientY:r.top+8}));
                    move(.25); const start=b.querySelector('.focus-photo.right').dataset.caption;
                    move(.75);
                    const cut=[...b.querySelectorAll('.focus-photo.open')];
                    const error=Math.max(...cut.map(e=>Math.abs(parseFloat(getComputedStyle(e).left)-parseFloat(e.style.left))));
                    const heights=[...b.querySelectorAll('.film-photo:not(.focus-photo)')].map(e=>parseFloat(e.style.height));
                    const growth=cut.some(e=>e.getAnimations().some(a=>a.id==='edge-growth'));
                    [start,b.querySelector('.focus-photo.right').dataset.caption,error,Math.min(...heights),growth]""")
                assert swipe[4]!=js("matchMedia('(prefers-reduced-motion:reduce)').matches"),swipe
                assert swipe[0]!=swipe[1] and swipe[2]<1 and 0<swipe[3]<=20, swipe
                until("[...document.querySelectorAll('.focus-photo.open')].every(t=>t.querySelector('img')?.naturalWidth)")
                assert js("document.querySelector('#timeScroll').getAttribute('aria-valuetext')")==zoomed
                js("""const t=document.querySelector('#timeline'),r=t.getBoundingClientRect();
                    t.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1,clientX:r.left+2,clientY:r.top+1}));""")
                until("!document.querySelector('#timeline.editing') && !document.querySelector('.focus-photo')")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#times').innerText===window.originalTimes && document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                framing = js("[document.querySelector('#times').innerText,document.querySelectorAll('.shoot:not([hidden])').length]")
                menu(".shoot")
                before = js("document.querySelectorAll('.shoot').length")
                action("Split shoot")
                until("document.querySelector('#timeline.editing')")
                def timeline_key(key, modifiers=""):
                    js(f"document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{{key:{json.dumps(key)},bubbles:true,{modifiers}}}))")
                time.sleep(.22)
                timeline_key("ArrowRight")
                until("document.querySelectorAll('.focus-photo.open').length===2 && [...document.querySelectorAll('.focus-photo.open')].every(t=>t.classList.contains('unavailable') || t.querySelector('img')?.naturalWidth)")
                assert js("document.querySelector('#times').innerText")!=framing[0]
                assert js("document.querySelector('#timeScroll').scrollWidth>document.querySelector('#timeScroll').clientWidth")
                timeline_key("Enter")
                until(f"document.querySelectorAll('.shoot').length==={before+1}")
                js("document.querySelector('#undo').click()")
                until(f"document.querySelectorAll('.shoot').length==={before}")
                js("document.querySelector('#redo').click()")
                until(f"document.querySelectorAll('.shoot').length==={before+1}")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'0',ctrlKey:true,bubbles:true}))")
                until("document.querySelector('#times').innerText===window.originalTimes && document.querySelector('#timeScroll').getAttribute('aria-disabled')==='true'")
                # Exercise both pointer workflows, including reversible lane displacement.
                js("""window.pickShoot=(i,mod={})=>document.querySelectorAll('.shoot')[i]
                    .dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1,...mod}));
                    window.hoverShoot=i=>document.querySelectorAll('.shoot')[i]
                    .dispatchEvent(new PointerEvent('pointermove',{bubbles:true}));
                    window.pickShoot(0);""")
                js("document.querySelector('.shoot').focus()")
                if engine=="edgechromium":
                    web_input("dispatchMouseEvent",type="mouseMoved",x=1,y=1)
                report=js("document.querySelector('#report').textContent")
                real_key("m",77,alt=True)
                until("document.querySelector('#timeline.editing')")
                until("document.querySelector('.merge-contours .source-bubble') && !document.querySelector('.merge-target')")
                until("document.querySelector('.merge-bubbles').style.opacity==='1'")
                until("document.querySelectorAll('.merge-stream[data-emitting=true]').length>=3")
                until("document.querySelectorAll('[data-origin=idle-shoot-0] circle').length>=12")
                assert js("!!document.querySelector('.merge-stream').parentElement.getAttribute('mask')")
                rest=js("""window.sourceBubble=document.querySelector('.merge-contours .source-bubble');
                    sourceBubble.getBoundingClientRect().right""")
                js("""const a=document.querySelector('.shoot'),r=a.getBoundingClientRect();
                    document.querySelector('#timeline').dispatchEvent(new PointerEvent('pointermove',
                        {bubbles:true,clientX:r.right+25,clientY:r.top+r.height/2}));""")
                if not js("matchMedia('(prefers-reduced-motion:reduce)').matches"):
                    until(f"sourceBubble.getBoundingClientRect().right>{rest}+2")
                height=js("document.querySelector('#timeline').clientHeight")
                js("""window.idleDots=[...document.querySelectorAll('[data-origin=idle-shoot-0] circle')];
                    window.hoverShoot(3);""")
                link = ".merge-stream[data-origin=link-shoot-0-to-shoot-3]"
                until(f"document.querySelector('.merge-target') && document.querySelector('{link}[data-emitting=true]')")
                assert js("document.querySelectorAll('.merge-stream[data-emitting=true]').length===1")
                assert js("document.querySelector('#timeline').clientHeight")==height
                if not reduced:
                    # The disconnected stream has stopped spawning. Its individual grains
                    # remain visible long past the old whole-stream fade, then retire.
                    time.sleep(.36)
                    assert js("""idleDots.some(c=>c.isConnected && c.style.opacity>.15 &&
                        getComputedStyle(c.parentElement).opacity>.9)""")
                    until("idleDots.every(c=>!c.isConnected)")
                    until(f"document.querySelectorAll('{link} circle').length>=15")
                    js(f"""window.linkDots=[...document.querySelectorAll('{link} circle')];
                        window.flight=linkDots.at(-4);window.lastX=flight.getAttribute('cx');
                        document.querySelector('#timeline').dispatchEvent(new PointerEvent('pointerleave'));""")
                    time.sleep(.36)
                    assert js("""flight.isConnected && flight.getAttribute('cx')!==lastX &&
                        flight.style.opacity>.1 && getComputedStyle(flight.parentElement).opacity>.9""")
                    until("linkDots.every(c=>!c.isConnected)")
                    js("window.hoverShoot(3)")
                    until(f"document.querySelector('{link} circle')")
                assert js("sourceBubble===document.querySelector('.merge-contours .source-bubble')")
                assert js("!document.querySelector('#measure').disabled && document.querySelector('#report').textContent==="+json.dumps(report))
                # A click elsewhere dismisses even when a destination was hovered.
                js("document.querySelector('#summary').click()")
                until("!document.querySelector('#timeline.editing') && !document.querySelector('.merge-contours path')")
                assert js("!document.querySelector('.shoot.picked') && document.activeElement.id!=='timeline'")
                js("""const headings=[...document.querySelectorAll('.destination')].filter(b=>!b.textContent.startsWith('Earlier shoot'));
                    function pick(b,mod){b.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1,...mod}));}
                    pick(headings[0],{}); pick(headings[2],{shiftKey:true}); pick(headings[1],{ctrlKey:true});""")
                assert js("document.querySelectorAll('.destination.picked').length")==2
                assert js("document.querySelectorAll('.shoot.picked').length")==2
                menu(".destination.picked")
                action("Merge shoots")
                js("window.targetShoot=[...document.querySelectorAll('.shoot')].findIndex(b=>b.classList.contains('picked')); window.hoverShoot(window.targetShoot)")
                until("document.querySelector('.merge-target') && document.querySelector('.merge-stream circle')")
                edit_count=js("edits.length")
                js("""const t=document.querySelector('#timeline');
                    t.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                    window.editedCanvas=document.querySelector('#scene'); window.editedTimes=document.querySelector('#times').innerText;
                    window.pickShoot(window.targetShoot);""")
                until(f"document.querySelectorAll('.shoot').length==={before}")
                assert js("document.querySelector('#scene')===window.editedCanvas && document.querySelector('#times').innerText===window.editedTimes")
                settled(edit_count+1)
                js("document.querySelector('#undo').click()")
                until(f"document.querySelectorAll('.shoot').length==={before+1}")
                settled(edit_count+2)
                js("document.querySelector('#redo').click()")
                until(f"document.querySelectorAll('.shoot').length==={before}")
                settled(edit_count+3)
                print("Verified split and merge completion, undo and redo in WebView2.",flush=True)
                real_click(".shoot:not([hidden])")
                rename_key=("Enter",13) if sys.platform=="darwin" else ("F2",113)
                selected_name = js("document.querySelector('.shoot[aria-pressed=true]').dataset.name")
                real_key(*rename_key)
                until("document.querySelector('#renameDialog').open")
                assert js("document.activeElement.id")=="shootName"
                assert js("document.activeElement.value")==selected_name
                assert js("document.activeElement.selectionEnd-document.activeElement.selectionStart")==len(selected_name)
                js("document.activeElement.value='Renamed test'")
                real_key("Enter",13)
                until("document.activeElement.classList.contains('destination') && document.activeElement.textContent.startsWith('Renamed test')")
                assert js("document.querySelector('#scene')===window.editedCanvas && document.querySelector('#times').innerText===window.editedTimes")
                menu(".destination[aria-pressed=true]")
                action("Change folder…")
                until("document.querySelector('#reviewDialog').open && !document.querySelector('#renameDialog').open")
                js("document.querySelector('#dialogCancel').click()")
                # Destination bands focus the map surface, while the heading stays selected.
                js("document.querySelector('#map').focus()")
                real_key(*rename_key)
                until("document.querySelector('#renameDialog').open && document.activeElement.value==='Renamed test'")
                real_key("Escape",27)
                js("document.querySelectorAll('.destination').forEach(b=>{if(b.textContent.startsWith('Earlier shoot')) b.id='existingTest'})")
                menu("#existingTest",keyboard=True)
                action("Browse destination folder…")
                until("[...document.querySelector('#dialogFiles').options].some(o=>o.text==='library-only.txt')")
                js("document.querySelector('#dialogCancel').click()")
                menu(".source",keyboard=True)
                action("Browse source files…")
                until("[...document.querySelector('#dialogFiles').options].some(o=>o.text.endsWith('notes.txt'))")
                with patch.object(sys.modules[api_type.__module__],"open_local") as opened:
                    for suffix in (".jpg",".mp4"):
                        js(f"""const list=document.querySelector('#dialogFiles');
                            list.selectedIndex=[...list.options].findIndex(o=>o.text.endsWith('{suffix}'));
                            list.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true,cancelable:true}}))""")
                        deadline=time.monotonic()+3
                        while not opened.called and time.monotonic()<deadline: time.sleep(.02)
                        assert opened.call_args.args[0].suffix==suffix
                        opened.reset_mock()
                js("document.querySelector('#dialogCancel').click()")
                js("document.querySelector('#detailsButton').click()")
                until("document.querySelector('#detailsDialog').open")
                details=js("document.querySelector('#detailsText').textContent")
                assert "notes.txt" in details and "Earlier shoot" in details and "Unhandled" in details
                js("document.querySelector('#detailsDialog button').click()")
                menu(".source")
                action("Show in timeline")
                until("document.activeElement.matches('#timeline .shoot')")
                js("""const b=document.querySelector('.folder.source'); b.focus();
                    b.dispatchEvent(new KeyboardEvent('keydown',{key:'t',altKey:true,bubbles:true,cancelable:true}))""")
                until("document.activeElement.matches('#timeline .shoot') && document.querySelector('#reviewMenu').hidden")
                menu(".source",keyboard=True)
                action("Zoom to selection")
                js("""const b=document.querySelector('#existingTest'); b.focus();
                    b.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}));
                    b.dispatchEvent(new KeyboardEvent('keydown',{key:'F10',shiftKey:true,bubbles:true}));""")
                until("!document.querySelector('#reviewMenu').hidden")
                assert js("[...document.querySelectorAll('#reviewMenu button')].find(b=>b.textContent==='Split shoot').disabled")
                action("Browse source files…")
                until("document.querySelector('#reviewDialog').open && document.querySelector('#dialogFiles').length===1")
                js("document.querySelector('#dialogCancel').click()")
                js("""const b=document.querySelector('.source'); b.focus();
                    for(let i=0;i<20 && document.querySelector('#status').textContent!=='1 unsupported';i++)
                        b.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}));
                    b.dispatchEvent(new KeyboardEvent('keydown',{key:'F10',shiftKey:true,bubbles:true}));""")
                until("!document.querySelector('#reviewMenu').hidden")
                action("Browse source files…")
                until("document.querySelector('#reviewDialog').open && document.querySelector('#dialogFiles').length===1 && document.querySelector('#dialogFiles').value.endsWith('notes.txt')")
                js("document.querySelector('#dialogCancel').click()")
                menu("#timeline")
                action("Fit")
                # On a warm cache the rescan can finish between two bridge calls.
                # Keep the early plan visible until the UI sends its cancellation.
                real_scan = module.scan
                def wait_for_cancel(*args, **kwargs):
                    result = real_scan(*args, **kwargs)
                    if not api._cancel.wait(15):
                        raise TimeoutError("Cancel shortcut did not reach the scanner")
                    return result
                with patch.object(module,"scan",wait_for_cancel):
                    js("document.querySelector('#openImport').click();document.querySelector('#scan').click()")
                    until("!document.querySelector('#cancelScan').hidden && !!document.querySelector('.shoot')")
                    js("""const cancel=document.querySelector('#cancelScan'); cancel.focus();
                        cancel.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));""")
                    until("document.querySelector('#scanMessage').textContent === 'Scan cancelled.'")
                assert js("document.activeElement.id === 'scan' && !document.querySelector('.shoot') && !document.querySelector('#files img')")
                print("Cancelled a WebGL re-scan after early results and restored scan focus.", flush=True)
                (source / "DCIM").rename(root / "held")
                (source / "DCIM").mkdir()
                js("document.querySelector('#scan').click()")
                until("document.querySelector('#scanMessage').textContent.startsWith('No supported captures')")
                until("!document.querySelector('#importDialog').open")
                js("document.querySelector('#openImport').click();document.querySelector('#patternButton').click();document.querySelector('#folderPattern').value='Discard';document.querySelector('#patternCancel').click()")
                assert Preferences.load() == saved_preferences
                js("document.querySelector('#patternButton').click();document.querySelector('#folderPattern').value='../outside';document.querySelector('#patternForm').requestSubmit()")
                until("document.querySelector('#patternError').textContent.length>0")
                js("document.querySelector('#folderPattern').value='New inbox/{date}';document.querySelector('#patternForm').requestSubmit()")
                until("!document.querySelector('#patternDialog').open")
                assert Preferences.load().search.pattern == "New inbox/{date}"
                original = source/"DCIM"/"photo.jpg"
                original.write_bytes(jpeg)
                def scan_for_import():
                    js("if(!document.querySelector('#importDialog').open) document.querySelector('#openImport').click();document.querySelector('#scan').click()")
                    until("!document.querySelector('#importButton').disabled")
                def begin_import():
                    js("if(!document.querySelector('#importDialog').open) document.querySelector('#openImport').click()")
                    js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'i',altKey:true,bubbles:true}))")
                scan_for_import()
                original.write_bytes(jpeg+b"changed")
                begin_import()
                until("document.querySelector('#scanMessage').textContent.includes('Source changed')")
                scan_for_import()
                folder = dest/api._groups[0][0]
                folder.mkdir(parents=True,exist_ok=True)
                collision = folder/original.name
                collision.write_bytes(b"existing")
                begin_import()
                until("document.querySelector('#scanMessage').textContent==='1 file verified.'")
                assert collision.read_bytes()==b"existing"
                assert any(p.read_bytes()==original.read_bytes() for p in folder.rglob("*.jpg"))
                scan_for_import()
                until("document.querySelector('#scanMessage').textContent.includes('0 to copy')")
                js("document.querySelector('#closeImport').click()")
                before=js("document.querySelector('#map').offsetHeight")
                js("""const divider=document.querySelector('#paneDivider');divider.focus();
                    divider.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',altKey:true,bubbles:true}));""")
                assert js("document.querySelector('#map').offsetHeight")==before-24
                js("document.querySelector('#paneDivider').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',altKey:true,bubbles:true}))")
                assert js("document.querySelector('#map').offsetHeight")==before
                js("window.importedShoot=[...document.querySelectorAll('.destination')].find(b=>b.textContent.startsWith('New inbox/'));document.querySelector('.source').click();importedShoot.click()")
                until("document.querySelectorAll('.folder[aria-pressed=true]').length===2")
                js("document.querySelector('.source').click()")
                assert js("importedShoot.getAttribute('aria-pressed')==='true' && document.querySelector('.source').getAttribute('aria-pressed')==='false'")
                js("""window.oldCanvas=document.querySelector('#scene');
                    document.querySelector('#map').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
                    document.querySelector('.source').click();
                    const loss=oldCanvas.getContext('webgl2').getExtension('WEBGL_lose_context');
                    oldCanvas.addEventListener('webglcontextlost',()=>setTimeout(()=>loss.restoreContext(),100),{once:true});
                    loss.loseContext();""")
                until("oldCanvas!==document.querySelector('#scene') && document.querySelector('.source[aria-pressed=true]')")
                js("document.querySelector('#openImport').click();document.querySelector('#settingsButton').click()")
                until("document.querySelector('#settingsDialog').open")
                with patch.object(sys.modules[api_type.__module__],"open_local") as opened:
                    js("document.querySelector('#openReports').click()")
                    deadline=time.monotonic()+3
                    while not opened.called and time.monotonic()<deadline: time.sleep(.02)
                    assert list(opened.call_args.args[0].glob("*.txt"))
                js("document.querySelector('#clearChecksums').click()")
                until("document.querySelector('#scanMessage').textContent.startsWith('Cache cleared')")
                empty_card,empty_library=root/"Empty card",root/"Empty library"
                (empty_card/"DCIM").mkdir(parents=True)
                empty_library.mkdir()
                for side,path in (("source",empty_card),("destination",empty_library)):
                    with patch.object(window,"create_file_dialog",return_value=[str(path)]):
                        js(f"document.getElementById('{side}').click()")
                        until(f"document.getElementById('{side}Path').textContent==={json.dumps(str(path))}")
                js("document.querySelector('#scan').click()")
                until("document.querySelector('#scanMessage').textContent.startsWith('No supported captures')")
                assert js("!document.querySelector('.shoot') && document.querySelector('#importButton').disabled")
                until("!document.querySelector('#importDialog').open")
                js("document.querySelector('#openImport').click()")
                output = root/"Chosen output"
                output.mkdir()
                js("document.querySelector('[aria-controls=destinationTip]').focus();document.activeElement.click()")
                assert js("!document.querySelector('#destinationTip').hidden && document.activeElement.ariaExpanded==='true'")
                js("document.activeElement.click()")
                assert js("document.querySelector('#destinationTip').hidden")
                assert js("document.querySelector('#settingsButton').offsetWidth===document.querySelector('#settingsButton').offsetHeight")
                js("window.patternOpened=false;new MutationObserver(m=>{if(m.length)window.patternOpened=true}).observe(document.querySelector('#patternDialog'),{attributes:true,attributeFilter:['open']})")
                with patch.object(window,"create_file_dialog",return_value=[str(output)]):
                    js("document.querySelector('#outputChoose').click()")
                    until(f"document.querySelector('#outputPath').textContent.startsWith({json.dumps(str(output))})")
                assert js("!window.patternOpened && !document.querySelector('#patternDialog').open")
                assert Preferences.load().search.output_base==str(output)
                (empty_card/"DCIM"/"notes.txt").write_text("Notes")
                js("document.querySelector('#scan').click()")
                until("document.querySelector('#scanMessage').textContent.includes('1 unsupported')")
                assert js("!!document.querySelector('.source') && !document.querySelector('.shoot')")
                if engine=="edgechromium":
                    js("if(!document.querySelector('#importDialog').open)document.querySelector('#openImport').click()")
                    js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'m',altKey:true}))")
                    until("document.activeElement.id==='copyMode'")
                    for key, code, mode in (("ArrowRight",39,"moveMode"),("ArrowLeft",37,"copyMode")):
                        for event in ("keyDown","keyUp"):
                            protocol("Input.dispatchKeyEvent",type=event,key=key,windowsVirtualKeyCode=code)
                        until(f"document.activeElement.id==='{mode}' && document.activeElement.checked && !document.querySelector('#transfer').disabled")
                with patch.object(sys.modules[api_type.__module__],"eject_available",return_value=False), \
                     patch.object(sys.modules[api_type.__module__],"eject_drive") as eject:
                    js("document.querySelector('#closeImport').click();document.querySelector('#openImport').click()")
                    until("document.querySelector('#sourceEject').disabled && document.querySelector('#destinationEject').disabled")
                    js("document.querySelector('#source').dispatchEvent(new KeyboardEvent('keydown',{key:'e',ctrlKey:true,bubbles:true}))")
                    eject.assert_not_called()
                with patch.object(sys.modules[api_type.__module__],"eject_available",return_value=True), \
                     patch.object(sys.modules[api_type.__module__],"eject_drive",side_effect=[OSError("Drive is in use"),None,None]) as eject:
                    js("document.querySelector('#closeImport').click();document.querySelector('#openImport').click()")
                    for side,expected in (("source","Drive is in use"),("source","Safe to unplug"),("destination","Destination drive ejected")):
                        until(f"!document.getElementById('{side}Eject').disabled")
                        js(f"document.getElementById('{side}').dispatchEvent(new KeyboardEvent('keydown',{{key:'e',ctrlKey:true,bubbles:true}}))")
                        until(f"document.querySelector('#scanMessage').textContent.includes('{expected}')")
                        assert js(f"document.activeElement.id==='{side}'")
                    assert [call.args[0] for call in eject.call_args_list]==[str(empty_card),str(empty_card),str(empty_library)]
            except Exception as error:
                failures.append(error)
            finally:
                window.destroy()

        with patch("comparison_cache.cache_file", return_value=root / "checks.sqlite3"), \
                patch("intake_settings.settings_file", return_value=root / "prefs.json"), \
                patch("diagnostics.report_folder",return_value=root/"logs"), \
                patch.object(sys.modules[api_type.__module__],"report_folder",return_value=root/"logs"):
            webview.start(test, gui=engine)
        if failures:
            raise failures[0]
