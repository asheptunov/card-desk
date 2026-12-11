"""Exercise the released filmstrip with sample captures."""
import sys
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from card_desk import CardDesk, Item


if __name__ == "__main__":
    root = tk.Tk()
    desk = CardDesk(root)
    if "--smoke-test" in sys.argv:
        # Check the compact layout first, then enable photo previews in the fixture below.
        desk.prefs.shoot_thumbnails=False
        desk.folder_flow.smooth_scrolling=False
        root.withdraw()
        source = Path.cwd().resolve()
        desk.card.set(str(source))
        start = datetime(2026, 9, 27, 14)
        desk.items = [Item(source/f"sample-{n}.jpg", 10, 0, start+timedelta(hours=h), "sample")
                      for n,h in enumerate((0,.25,25,50,53))]
        desk.items[0].match = desk.items[1].match = desk.items[2].match = str(source/"existing.jpg")
        desk.groups = [("New shoot",desk.items[3:])]
        desk.refresh()
        root.update_idletasks()
        timeline = desk.timeline
        assert list(map(len,timeline.clusters)) == [2,1,2]
        timeline.step(1)
        assert timeline.selected == [0,1]
        desk.show_shoot(desk.items[0])
        assert (Path("."),None,"found") in desk.folder_flow.timeline_selection
        desk.browse_item(desk.items[0])
        browser = next(w for w in root.winfo_children() if isinstance(w,tk.Toplevel))
        assert browser.title() == "Other existing files · 2 files"
        browser.destroy()
        timeline.layer.set("Rows by shoot")
        timeline.change(timeline.layer)
        assert len(timeline.boxes) == 3
        from types import SimpleNamespace
        a,b,y,points,_ = timeline.boxes[0]
        pointer = SimpleNamespace(x=int((a+b)/2),y=int(y+12-timeline.plot.canvasy(0)))
        bodies = timeline.plot.find_withtag("shoot-body")
        timeline.motion(pointer)
        tip = timeline.plot.find_withtag("tip")
        pointer.y += 1
        timeline.motion(pointer)
        assert tip and timeline.plot.find_withtag("tip") == tip
        assert timeline.plot.find_withtag("shoot-body") == bodies
        timeline.plot.configure(scrollregion=(0,0,400,3000))
        timeline.wheel(SimpleNamespace(delta=-15))
        assert timeline.plot.yview()[0] > 0 and not timeline.plot.find_withtag("tip")
        timeline.select_file(3)
        assert desk.map.destination == "New shoot" and not desk.edit_buttons[0].instate(["disabled"])
        route = (Path("."),"New shoot","copy")
        assert route in desk.folder_flow.selected_routes
        timeline.clear_selection()
        assert timeline.selected is None
        desk.choose_flow(*route)
        assert timeline.highlighted == {i.path for i in desk.items[3:]}
        desk.folder_flow.set_hover(route)
        desk.folder_flow.set_hover(None)
        # Map off screen to exercise real geometry, bind dispatch and scrollbars.
        root.geometry("+10000+10000")
        root.deiconify()
        root.update()
        timeline.fit()
        root.update()
        flow = desk.folder_flow
        cache = flow.hover_surface
        grid = timeline.plot.find_withtag("grid")
        flow.set_hover(("source",Path(".")))
        root.update_idletasks()
        flow.set_hover(None)
        root.update_idletasks()
        assert cache is not None and flow.hover_surface is cache
        assert timeline.plot.find_withtag("grid") == grid
        assert timeline.plot.winfo_height() >= 44
        assert len(timeline.plot.find_withtag("group-label")) == len(timeline.boxes)
        assert not timeline.plot.find_withtag("shoot-status")
        assert timeline.legend.master == timeline.hscroll.master
        assert desk.browse_source_btn.master.master == timeline.action_bar
        assert all(timeline.axis.type(i)=="text" for i in timeline.axis.find_all())
        assert len(timeline.plot.find_withtag("bottom-tick")) > len(timeline.axis.find_all())
        panes = timeline.master
        assert not panes.initial_fit_pending
        initial_height = timeline.winfo_height()
        full_rows = timeline.rows_height
        timeline.zoom(1/timeline.span,0)
        root.update()
        assert timeline.rows_height < full_rows
        assert timeline.winfo_height() == initial_height
        timeline.xview("moveto",.5)
        root.update()
        assert timeline.winfo_height() == initial_height
        timeline.fit()
        root.update()
        assert timeline.winfo_height() == initial_height
        timeline.move_divider(-24)
        root.update()
        chosen_height = timeline.winfo_height()
        assert chosen_height != initial_height
        timeline.zoom(.01,0)
        root.update()
        assert timeline.winfo_height() == chosen_height
        timeline.fit()
        panes.sash_place(0,0,panes.winfo_height()+500)
        root.update()
        assert timeline.plot.winfo_height() >= 40
        assert timeline.plot.master.winfo_y()+timeline.plot.master.winfo_height() <= timeline.winfo_height()
        timeline.plot.event_generate("<Control-Shift-MouseWheel>",delta=120,x=100,y=14)
        root.update()
        assert timeline.width < timeline.span
        timeline.xview("moveto",1)
        assert abs(timeline.hscroll.get()[1]-1) < .00001
        timeline.xview("moveto",0)
        timeline.zoom(3600/timeline.width,0)
        assert len(timeline.boxes)==1 and timeline.boxes[0][-1]==[0,1]
        assert len(timeline.plot.find_withtag("file-label"))==2
        timeline.zoom(1/60,0)
        for offset in (90, 240, 600):
            timeline.set_offset(offset)
            a,b,_,points,group = timeline.boxes[0]
            assert (a,b)==timeline.bounds and group==[0,1]
            assert not any(a<=x<=b for x,_ in points)
            assert not timeline.plot.find_withtag("file-label")
        timeline.set_offset(870)
        assert timeline.boxes[0][0]==timeline.bounds[0]
        assert abs(timeline.boxes[0][1]-sum(timeline.bounds)/2)<1
        desk.folder_flow.layout()
        root.update_idletasks()
        for route,edge in desk.folder_flow.edges.items():
            flow = desk.folder_flow
            a,_,c,_ = flow.curves[route]
            y = round((a+c)/2)-flow.display_origin[1]
            if 0 <= y < flow.display_bitmap.height:
                colors = {flow.display_bitmap.getpixel((x,y)) for x in range(10,38)}
                assert (len(colors)>1) == (route[2]=="copy")
                from folder_map import rgb
                assert rgb(flow.target_styles[edge]["fill"]) in colors
        timeline.set_offset(0)
        timeline.zoom(.0000001,0)
        assert timeline.width == 1 and timeline.plot.find_withtag("file-label")
        timeline.zoom(.25)
        assert timeline.width == 1
        timeline.toggle_relative()
        assert any(timeline.axis.itemcget(t,"text").startswith("+") for t in timeline.axis.find_all()
                   if timeline.axis.type(t)=="text")
        before_scroll = timeline.plot.yview()
        timeline.scroll(3)
        if timeline.rows_height <= timeline.plot.winfo_height()-4:
            assert timeline.plot.yview() == before_scroll
        else:
            assert timeline.plot.yview()[0] >= before_scroll[0]
        timeline.fit()
        assert timeline.hscroll.get() == (0.,1.)
        import tempfile
        import time
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            photos = []
            for i,color in enumerate(("red","green","blue","yellow")):
                path = Path(folder)/f"frame-{i}.jpg"
                Image.new("RGB",(120,80),color).save(path)
                if i==1:
                    raw = path.with_suffix(".ARW")
                    raw.write_bytes(b"sample header"+path.read_bytes())
                    path = raw
                photos.append(Item(path,path.stat().st_size,0,start+timedelta(minutes=i),"sample"))
            desk.card.set(folder)
            desk.items = photos
            desk.groups = [("Portraits",photos)]
            desk.prefs.shoot_thumbnails = True
            desk.refresh()
            root.update()
            assert len(timeline.tiles)==1
            a,b,top,bottom,i=timeline.tiles[0]
            assert bottom-top==84 and timeline.tile_counts[i].endswith("of 4 in this interval")
            assert timeline.plot.find_withtag("density") and not timeline.plot.find_withtag("group-label")
            def check_full_stripes():
                body = timeline.plot.coords(timeline.plot.find_withtag("shoot-body")[0])
                heights = [y for stripe in timeline.plot.find_withtag("shoot-stripes")
                           for y in timeline.plot.coords(stripe)[1::2]]
                assert (min(heights),max(heights)) == (body[1],body[3])
                assert not timeline.plot.find_withtag("shoot-status")
            check_full_stripes()
            timeline.pick(SimpleNamespace(x=(a+b)/2,y=(top+bottom)/2-timeline.plot.canvasy(0)))
            assert timeline.current==i
            timeline.zoom(.75,0)
            until = time.monotonic()+5
            while len(timeline.plot.find_withtag("shoot-photo"))<3 and time.monotonic()<until:
                root.update()
                time.sleep(.01)
            assert len(timeline.plot.find_withtag("shoot-photo"))==3
            a,b,top,bottom,i=timeline.tiles[1]
            timeline.pick(SimpleNamespace(x=(a+b)/2,y=(top+bottom)/2-timeline.plot.canvasy(0)))
            assert timeline.current==i==1 and timeline.selected==[0,1,2,3]
            framing = timeline.viewport()
            desk.editor.start("split")
            timeline.motion(SimpleNamespace(x=a+(b-a)*.25,y=(top+bottom)/2-timeline.plot.canvasy(0)))
            assert desk.editor.target=="Portraits" and desk.editor.cut==1
            assert timeline.viewport()==framing
            until = time.monotonic()+3
            while len(timeline.plot.find_withtag("split-photo"))<2 and time.monotonic()<until:
                root.update()
                time.sleep(.01)
            assert len(timeline.plot.find_withtag("split-photo"))==2
            timeline.axis.event_generate("<ButtonPress-1>",x=4,y=2)
            assert desk.editor.mode is None and not timeline.plot.find_withtag("split-photo")
            desk.prefs.shoot_thumbnails=False
            timeline.draw()
            assert not timeline.tiles and not timeline.images.wanted
            check_full_stripes()
            import queue
            results = queue.SimpleQueue()
            for matched in (False,True):
                timeline.images.decode((photos[0].path,photos[0].size,photos[0].stamp,matched),results)
            original = results.get()[1]
            hazed = results.get()[1]
            expected = Image.blend(original,Image.new("RGB",original.size,"#f6f8f8"),.30)
            assert hazed.tobytes() == expected.tobytes() != original.tobytes()
        flow = desk.folder_flow
        flow.smooth_scrolling = flow.allow_motion = True
        def finish_motion(motion):
            until = time.monotonic()+2
            while motion.target is not None and time.monotonic()<until:
                root.update()
                time.sleep(.01)
            assert motion.target is None

        timeline.fit()
        timeline.zoom(.5,0)
        timeline.zoom(.5,0)
        assert timeline.view_motion.target == (0,timeline.span/4)
        finish_motion(timeline.view_motion)
        assert timeline.width == timeline.span/4
        timeline.axis.event_generate("<MouseWheel>",delta=-120)
        finish_motion(timeline.view_motion)
        assert timeline.view_start > timeline.first
        timeline.plot.focus_force()
        timeline.plot.event_generate("<Right>")
        assert timeline.view_motion.target
        timeline.xview("moveto",0)
        assert timeline.view_start == timeline.first and timeline.view_motion.target is None
        flow.canvas.configure(scrollregion=(0,0,500,3000))
        flow.canvas.event_generate("<MouseWheel>",delta=-120)
        assert flow.scroll_motion.target
        finish_motion(flow.scroll_motion)
        assert flow.canvas.yview()[0] > 0
        flow.layout()
        panes.sash_place(0,0,0)
        root.update()
        flow.yview("moveto",0)
        route=next(iter(flow.edges))
        a,b,c,e=flow.curves[route]
        original_height=flow.height
        original_width=timeline.width
        pointer_y=min(round((a+c)/2),flow.canvas.winfo_height()-2)
        flow.canvas.event_generate("<Control-MouseWheel>",delta=120,x=20,y=pointer_y)
        assert flow.zoom_motion.target[0] > 1
        finish_motion(flow.zoom_motion)
        assert flow.height > original_height and timeline.width == original_width
        top,_,bottom,_=flow.curves[route]
        assert abs((bottom-top)/(c-a)-flow.zoom_scale)<.001
        anchored_y=top+(pointer_y-a)*flow.zoom_scale
        assert abs(anchored_y-flow.canvas.canvasy(pointer_y))<2
        flow.allow_motion = False
        button=flow.nodes["source",route[0]][0]
        button.focus_force()
        root.update()
        modifier="Command" if sys.platform=="darwin" else "Control"
        button.event_generate(f"<{modifier}-plus>")
        assert flow.zoom_scale > 2 and flow.zoom_motion.target is None
        button.event_generate(f"<{modifier}-0>")
        assert flow.zoom_scale == 1 and flow.height == original_height
        desk.map_zoom_buttons[1].invoke()
        assert flow.zoom_scale == 2 and flow.curves[route] == (a,b,a+2*(c-a),b+2*(e-b))
        root.update_idletasks()
        frame = flow.display_bitmap
        position = flow.canvas.canvasy(0)
        flow.yview("moveto",(position+3)/flow.height)
        root.update_idletasks()
        assert flow.canvas.canvasy(0) > position and flow.display_bitmap is frame
        desk.map_zoom_buttons[2].invoke()
        assert not flow.canvas.find_withtag("particles")
        timeline.fit_view()
        assert timeline.width == timeline.span and timeline.view_motion.target is None
        # Exercise the posted menus without entering a platform-native menu event loop.
        from unittest.mock import patch
        def posted_menu(widget, x, y, expected):
            with patch.object(expected, "tk_popup") as popup:
                widget.event_generate("<<ContextMenu>>",x=round(x),y=round(y))
                popup.assert_called_once()
            root.tk.call(expected.cget("postcommand"))
            return {expected.entrycget(n,"label"):n for n in range(expected.index("end")+1)
                    if expected.type(n)=="command"}

        panes.sash_place(0,0,panes.winfo_height()//2)
        root.update()
        timeline.fit()
        last = timeline.boxes[0][3][1]
        labels = posted_menu(timeline.plot,last[0],timeline.boxes[0][2]+10,desk.action_menu)
        assert timeline.current == last[1]
        before = list(desk.groups)
        desk.action_menu.invoke(labels["Split shoot"])
        assert desk.editor.mode=="split"
        desk.editor.step(1)
        flow.smooth_scrolling = flow.allow_motion = True
        def settle_edit():
            import time
            samples = []
            deadline = time.monotonic()+2
            draw = timeline.draw
            def sample():
                samples.append(desk.editor.progress)
                draw()
            with patch.object(timeline,"draw",sample):
                while desk.editor.origins and time.monotonic()<deadline:
                    root.update()
                    time.sleep(.008)
            assert any(0<f<1 for f in samples) and not desk.editor.origins,samples
        desk.editor.apply()
        assert len(desk.groups)==len(before)+1
        settle_edit()
        desk.restore_edit()
        assert desk.groups==before
        settle_edit()
        desk.restore_edit(True)
        settle_edit()
        desk.merge_button.invoke()
        assert desk.editor.mode=="merge"
        desk.editor.step(1)
        desk.editor.apply()
        assert len(desk.groups)==len(before)
        settle_edit()
        flow.smooth_scrolling = flow.allow_motion = False
        labels = posted_menu(timeline.plot,1,1,desk.timeline_background)
        assert "Zoom to selection" in labels and "Split shoot" not in labels

        desk.items[0].match = str(Path(desk.prefs.layout.staging)/"Existing"/"old.jpg")
        desk.groups = [("Portraits",desk.items[1:])]
        desk.destinations = {"Existing":2}
        desk.ignored = ["notes.txt"]
        desk.refresh()
        root.update()
        for route, (a,b,c,e) in flow.curves.items():
            x = sum(flow.body_edges)/2
            labels = posted_menu(flow.canvas,x,(a+b+c+e)/4-flow.canvas.canvasy(0),desk.map_actions)
            assert (desk.map.source,desk.map.destination,desk.map.band)==route
            assert desk.map_actions.entrycget(labels["Change folder…"],"state")==("normal" if route[2]=="copy" else "disabled")
            assert ("Browse destination folder…" in labels)==(route[2]=="found")
        for target,item in flow.sections.items():
            left,top,right,bottom = flow.canvas.coords(item)
            labels = posted_menu(flow.canvas,(left+right)/2,(top+bottom)/2-flow.canvas.canvasy(0),desk.map_actions)
            assert desk.map.band==target[2]
            if target[2]=="unsupported":
                assert desk.map.paths()=={desk.map.root/"notes.txt"}
        source_key = next(iter(desk.map.sources))
        labels = posted_menu(flow.nodes["source",source_key][0],4,4,desk.map_actions)
        assert desk.map.source==source_key and desk.map.destination is None and desk.map.band is None
        labels = posted_menu(flow.canvas,1,1,desk.map_background)
        desk.map_background.invoke(labels["Zoom to selection"])
        assert flow.zoom_scale>1 and timeline.width==timeline.span
        _,top,bottom = flow.selection_extents()[0]
        assert flow.canvas.canvasy(0)-2 <= top <= bottom <= flow.canvas.canvasy(flow.canvas.winfo_height())+2


        # Interrupt a fade, then compare both the CPU surface and the photo
        # actually handed to Tk with an independently composed destination.
        from PIL import ImageTk
        desk.card.set(str(source))
        desk.items = [Item(source/f"DCIM-{n%3}"/f"{n}.jpg",10,0,start+timedelta(minutes=n),"sample")
                      for n in range(36)]
        desk.groups = [(f"Shoot {i}",desk.items[i*12:i*12+12]) for i in range(3)]
        desk.refresh()
        root.update()
        flow.allow_motion = flow.animate = True
        for target in (next(iter(flow.edges)),("source",Path("DCIM-2")),("destination","Shoot 1")):
            flow.set_hover(target)
            root.update_idletasks()
            root.after(20,root.quit)
            root.mainloop()
        root.after(180,root.quit)
        root.mainloop()
        cache = flow.hover_surface
        assert cache.grains and flow.canvas.find_withtag("particles")
        # The destination heading accelerates only its own visible copy routes.
        focused = next(route for route in cache.grains if route in flow.emphasized)
        idle = next(route for route in cache.grains if route not in flow.emphasized)
        root.after(500,root.quit)
        root.mainloop()
        start_focus,start_idle = (flow.flow_clocks[route][0] for route in (focused,idle))
        first = ImageTk.getimage(flow.flow_image).tobytes()
        root.after(110,root.quit)
        root.mainloop()
        assert first != ImageTk.getimage(flow.flow_image).tobytes()
        focus_travel = flow.flow_clocks[focused][0]-start_focus
        idle_travel = flow.flow_clocks[idle][0]-start_idle
        assert 9 < focus_travel/idle_travel < 11
        print(f"Classic focused/idle ribbon travel ratio {focus_travel/idle_travel:.2f}",flush=True)
        expected = cache.paint(*flow.hover_state()).tobytes()
        assert flow.display_bitmap.tobytes() == expected
        rendered = ImageTk.getimage(flow.curve_image)
        assert rendered.convert("RGB").tobytes() == expected
        assert rendered.getchannel("A").getextrema() == (255,255)
        assert not cache.pending_tiles and not flow.fade_clock.precise
        from prototypes.gpu_preview import chart_snapshot
        snapshot = chart_snapshot(desk)
        assert len(snapshot["routes"]) == len(flow.edges) == 9
        assert sum(len(shoot["times"]) for shoot in snapshot["shoots"]) == snapshot["captures"] == 36
        for shoot in snapshot["shoots"]:
            assert {snapshot["routes"][i]["dst"] for i in shoot["routes"]} == {shoot["dst"]}
        # Mixed shoots stay editable when a different capture represents the segment.
        mixed, middle, last = [name for name,_ in desk.groups]
        match = desk.items[0]
        match.match = str(Path(desk.prefs.layout.staging)/mixed/match.path.name)
        desk.destinations = {mixed:1}
        desk.groups[0] = (mixed,desk.items[1:12])
        before = list(desk.groups)
        desk.refresh()
        timeline.layer.set("All shoots")
        timeline.fit()
        for factor in (.25,4):
            timeline.zoom(factor)
            timeline.select_file(0)
            assert desk.merge_button.instate(["!disabled"])
        timeline.fit()
        def point_at(name,state=0):
            a,b,y,_,_ = next(box for box in timeline.boxes if timeline.group_name(box[4][0])==name)
            return SimpleNamespace(x=(a+b)/2,y=y+8-timeline.plot.canvasy(0),state=state)
        timeline.pick(point_at(mixed))
        flow.nodes["destination",last][0].event_generate("<Shift-Button-1>")
        assert desk.editor.selected=={mixed,middle,last}
        timeline.pick(point_at(middle,4))
        assert desk.editor.selected=={mixed,last}
        heading = flow.nodes["destination",last][0]
        heading.focus_force()
        root.update()
        heading.event_generate("<Alt-m>")
        assert desk.editor.mode=="merge"
        timeline.motion(point_at(last))
        assert desk.editor.target==last and desk.groups==before
        desk.timeline_menu(SimpleNamespace())
        assert desk.editor.mode is None and desk.groups==before
        desk.merge_button.invoke()
        timeline.pick(point_at(last))
        assert [n for n,_ in desk.groups]==[middle,last]
        assert len(dict(desk.groups)[last])==23
        assert match.path not in desk.map.target
        desk.restore_edit()
        assert desk.groups==before
        timeline.zoom(.58,0)
        finish_motion(timeline.view_motion)
        timeline.set_offset(timeline.span*.05)
        edit_view=timeline.viewport()
        point = point_at(mixed)
        root.focus_force()
        timeline.plot.event_generate("<Button-1>",x=round(point.x),y=round(point.y))
        root.update()
        assert root.focus_get()==timeline.plot
        def submit_rename():
            field = root.focus_get()
            assert field.get()==mixed and field.selection_present()
            field.delete(0,"end")
            field.insert(0,"Renamed from timeline")
            field.event_generate("<Return>")
        root.after(80,submit_rename)
        timeline.plot.event_generate(f"<{desk.rename_key}>")
        root.update()
        heading = flow.nodes["destination","Renamed from timeline"][0]
        assert root.focus_get()==heading
        assert timeline.viewport()==edit_view
        assert dict(desk.groups)["Renamed from timeline"]==dict(before)[mixed]
        root.after(80,lambda:root.grab_current().event_generate("<Escape>"))
        heading.event_generate(f"<{desk.rename_key}>")
        root.update()
        assert root.grab_current() is None
        desk.restore_edit()
        assert desk.groups==before
        root.destroy()
    else:
        root.mainloop()
