"""Direct manipulation of the Classic import timeline."""
from bisect import bisect_left
from itertools import pairwise
from collections import OrderedDict
import sys

from review import combine_shoots, split_name
from timeline_navigation import ViewMotion


class ShootEditor:
    def __init__(self, desk):
        self.desk = desk
        self.t = desk.timeline
        self.edge_images = OrderedDict()
        self.motion = ViewMotion(self.t.plot)
        self.dismiss_tag = f"ShootEdit-{id(self)}"
        self.tagged = []
        self.t.plot.bind_class(self.dismiss_tag, "<ButtonPress-1>", self.dismiss_outside)
        self.reset()

    def dismiss_outside(self, event):
        self.cancel()
        return "break"

    def watch_outside(self, widget):
        if widget is self.t.plot:
            return
        widget.bindtags((self.dismiss_tag, *widget.bindtags()))
        self.tagged.append(widget)
        for child in widget.winfo_children():
            self.watch_outside(child)

    def reset(self):
        for widget in self.tagged:
            if widget.winfo_exists():
                widget.bindtags(tuple(tag for tag in widget.bindtags() if tag != self.dismiss_tag))
        self.tagged.clear()
        self.motion.cancel()
        self.origins = {}
        self.mode = None
        self.selected = set()
        self.anchor = None
        self.target = None
        self.lifts = {}
        self.gaps = {}
        self.cut = None
        self.midpoints = []
        self.t.plot.configure(cursor="")

    def cancel(self):
        selection,anchor = self.selected,self.anchor
        self.t.view_motion.cancel()
        self.reset()
        self.selected,self.anchor = selection,anchor
        self.desk.scope.set(self.desk.map.caption() if self.desk.map else "")
        self.t.draw()

    def pick(self,event,hit):
        if self.mode:
            self.hover(event,hit)
            if self.target:
                self.apply()
            else:
                self.cancel()
            return True
        if not hit:
            return False
        name = self.t.routes[hit[2][0]][1]
        return self.pick_name(name,getattr(event,"state",0))

    def pick_name(self,name,state,order=None):
        t = self.t
        toggle = 8 if sys.platform=="darwin" else 4
        if self.mode or self.desk.busy or not state & (1|toggle) or name not in self.desk.map.incoming:
            return False
        previous = self.selected or {self.desk.map.destination}
        order = order or [t.routes[c[0]][1] for c in t.clusters if not t.cluster_found[c[0]]]
        anchor = self.anchor or self.desk.map.destination
        if state & 1 and anchor in order:
            lo,hi = sorted((order.index(anchor),order.index(name)))
            names = set(order[lo:hi+1])
        elif state & toggle:
            names = (previous & set(order)) ^ {name}
            anchor = name
        else:
            return False
        if names:
            active = name if name in names else next(n for n in order if n in names)
            cluster = next(c for c in t.clusters if t.routes[c[0]][1]==active)
            t.select_file(cluster[0])
        else:
            self.desk.reset_selection()
        self.selected,self.anchor = names,anchor
        t.flow.timeline_selection = {route for routes in (t.route_set(c) for c in t.clusters
                                     if t.routes[c[0]][1] in names) for route in routes}
        t.flow.highlight()
        self.desk.update_review_actions()
        t.draw()
        return True

    def start(self,mode):
        d,t = self.desk,self.t
        i = d.selected()
        if i is None or d.busy:
            return
        name,files = d.groups[i]
        selected = self.selected or {name}
        if mode=="split" and (len(files)<2 or len(selected)>1):
            return
        if mode=="merge" and len(d.groups)<2:
            return
        self.reset()
        t.preview(None)
        self.mode,self.selected = mode,selected
        if t.layer.get() not in t.shoot_views:
            t.layer.set(t.shoot_views[0])
        if t.day.get()!="All dates" and not any(item.when.date().isoformat()==t.day.get() for item in files):
            t.day.set("All dates")
            t.fit()
        if mode=="split":
            self.times = [(item.when-t.first).total_seconds() for item in files]
            self.midpoints = [(a+b)/2 for a,b in pairwise(self.times)]
            current = t.items[t.current] if t.selected else None
            self.cut = (max(1,files.index(current)) if current in files else
                        max(range(1,len(files)),key=lambda j:self.times[j]-self.times[j-1]))
            offset,width = t.viewport()
            duration = max(1, self.times[-1]-self.times[0])
            if duration < width/3 or (width >= t.span and duration*1.12 < width):
                span = min(t.span, duration*1.12)
                t.move_view((self.times[0]+self.times[-1]-span)/2,span)
            elif self.times[-1]<offset or self.times[0]>offset+width:
                t.move_view(self.midpoints[self.cut-1]-width/2,width)
        self.watch_outside(d.root)
        t.plot.configure(cursor="crosshair" if mode=="split" else "hand2")
        t.plot.focus_set()
        t.draw()
        self.hint()

    def hint(self):
        if self.mode=="split":
            msg = "Choose a gap to split the shoot"
            if self.target:
                msg = f"Split before {dict(self.desk.groups)[self.target][self.cut].path.name}"
        elif self.target:
            msg = f"Merge into {self.target}"
        else:
            msg = "Choose the destination shoot"
        self.t.caption.set(msg+" · ← / → to preview · Enter to apply · Esc to cancel")
        self.desk.bottom_hint.configure(textvariable=self.t.caption)

    def candidates(self):
        names = [n for n,_ in self.desk.groups]
        return [n for n in names if (n in self.selected)==(len(self.selected)>1)]

    def hover(self,event,hit):
        name = self.t.routes[hit[2][0]][1] if hit else None
        cut = self.cut
        if self.mode=="split" and name in self.selected:
            left,right = self.t.bounds
            offset,width = self.t.viewport()
            when = offset+width*(event.x-left)/max(1,right-left)
            j = bisect_left(self.midpoints,when)
            cut = min(range(max(0,j-1),min(len(self.midpoints),j+1)),key=lambda k:abs(self.midpoints[k]-when))+1
        elif self.mode!="merge" or name not in self.candidates():
            name = None
        self.preview(name,cut)

    def step(self,direction):
        if self.mode=="split":
            self.preview(next(iter(self.selected)),max(1,min(len(self.midpoints),(self.cut or 1)+direction)))
        else:
            names = self.candidates()
            if names:
                i = names.index(self.target) if self.target in names else (-1 if direction>0 else 0)
                self.preview(names[(i+direction)%len(names)],None)

        if self.target:
            files = dict(self.desk.groups)[self.target]
            when = self.midpoints[self.cut-1] if self.mode=="split" else (files[0].when-self.t.first).total_seconds()
            offset,width = self.t.viewport()
            if not offset<=when<=offset+width:
                self.t.move_view(when-width/2,width)
            for _,_,top,_,cluster in self.t.boxes:
                if self.t.routes[cluster[0]][1]==self.target:
                    if not self.t.plot.canvasy(0)<=top<=self.t.plot.canvasy(self.t.plot.winfo_height()-20):
                        self.t.plot.yview_moveto(top/max(1,self.t.rows_height))
                    break

    def preview(self,name,cut):
        if (name,cut)==(self.target,self.cut):
            return
        self.target,self.cut = name,cut
        old = self.lifts.copy()
        target = {}
        if self.mode=="merge" and name:
            boxes = [(a,b,y-self.lifts.get(c[0],0),c[0],self.t.routes[c[0]][1]) for a,b,y,_,c in self.t.boxes]
            lane = next((y for _,_,y,_,n in boxes if n==name),None)
            members = [box for box in boxes if box[2]==lane and box[4] in self.selected|{name}]
            if len(members)>1:
                left,right = min(box[0] for box in members),max(box[1] for box in members)
                lanes = sorted({box[2] for box in boxes})
                for a,b,y,i,n in boxes:
                    if y!=lane or n in self.selected|{name} or a<left or b>right:
                        continue
                    def available(row):
                        return row!=lane and not any(top+target.get(idx,0)==row and a<end+4 and b+4>start
                                                     for start,end,top,idx,_ in boxes)
                    free = next((row for row in lanes if available(row)),lanes[-1]+self.t.track_height)
                    if free not in lanes:
                        lanes.append(free)
                    target[i] = free-y
        gaps = self.gaps.copy()
        next_cut = cut if self.mode=="split" and name else None
        if next_cut:
            gaps.setdefault(next_cut,0)
        self.hint()
        def frame(f):
            self.lifts = {i:(1-f)*old.get(i,0)+f*target.get(i,0) for i in old.keys()|target.keys()}
            self.gaps = {j:(1-f)*amount+f*(j==next_cut) for j,amount in gaps.items() if f<1 or j==next_cut}
            self.t.draw()
        self.motion.move((0,),(1,),frame,self.t.flow.allow_motion and self.t.flow.smooth_scrolling,
                         duration=.29 if self.mode=="split" else .16)

    def cut_edges(self,cut,amount,box):
        left,right,_ = box
        axis_left,axis_right = self.t.bounds
        offset,span = self.t.viewport()
        midpoint = self.midpoints[cut-1]
        half = (self.times[cut]-self.times[cut-1])*amount/2
        return [max(left,min(right,axis_left+(v-offset)*(axis_right-axis_left)/span))
                for v in (midpoint-half,midpoint+half)]

    def decorate(self):
        if not self.mode:
            return
        t = self.t
        boxes = {}
        for a,b,y,_,c in t.boxes:
            name = t.routes[c[0]][1]
            if name in self.selected or name==self.target:
                boxes[name] = a,b,y
                if name==self.target and self.mode=="merge":
                    t.plot.create_rectangle(a+2,y+4,b-2,y+t.track_height-6,outline="#8ccfbc",width=5)
                color = "#007e67" if name==self.target else "#285779"
                if self.mode=="merge" and (len(self.selected)>1 or self.target):
                    t.plot.create_rectangle(a+1,y+2,b-1,y+t.track_height-4,outline=color,width=2)
        if self.mode=="split" and self.gaps:
            box = boxes.get(next(iter(self.selected)))
            if box:
                a,b,y = box
                for cut,amount in self.gaps.items():
                    x1,x2 = self.cut_edges(cut,amount,box)
                    if x2>x1+1:
                        t.plot.create_rectangle(x1,y+2,x2,y+t.track_height-4,fill=t.plot.cget("background"),outline="")
                    for x,side in ((x1,-1),(x2,1)):
                        t.plot.create_line(x,y+2,x,y+t.track_height-4,fill="#007e67",width=2)
                        if self.target and cut==self.cut:
                            t.plot.create_polygon(x,y+2,x+side*6,y+2,x,y+9,fill="#165d55")
                    if amount>.02:
                        files = dict(self.desk.groups)[next(iter(self.selected))]
                        self.edge_photo(files[cut-1],x1,y,amount,-1)
                        self.edge_photo(files[cut],x2,y,amount,1)
        if self.mode=="merge" and self.target in boxes:
            a,b,y = boxes[self.target]
            for n in self.selected-{self.target}:
                if n in boxes:
                    l,r,top = boxes[n]
                    t.plot.create_line((l+r)/2,top+8,(a+b)/2,y+8,arrow="last",fill="#007e67",width=3)
        self.hint()

    def edge_photo(self,item,x,top,amount,side):
        t = self.t
        scale = .38+.62*round(amount*8)/8
        width,height = round(106*scale),round(68*scale)
        left,right = t.bounds
        x = min(right-width/2,max(left+width/2,x+side*width/2))
        y = max(t.plot.canvasy(0)+height/2,min(t.plot.canvasy(t.plot.winfo_height())-height/2,
                top+t.track_height-5-height/2))
        a,b = x-width/2,x+width/2
        t.plot.create_polygon(a,y,a+5,y-height/2,b-5,y-height/2,b,y,b-5,y+height/2,a+5,y+height/2,
                              smooth=True,fill="#d5e6e1",outline="#368e78",width=2)
        key = item.path,item.size,item.stamp,bool(item.match)
        photo = t.images.get(key) if item.path.suffix.lower() in t.photo_types else False
        if photo:
            from PIL import ImageTk
            variant = key,width,height
            if variant not in self.edge_images:
                image = ImageTk.getimage(photo)
                image.thumbnail((max(1,width-10),max(1,height-16)))
                self.edge_images[variant] = ImageTk.PhotoImage(image,master=t)
                if len(self.edge_images)>48:
                    self.edge_images.popitem(last=False)
            self.edge_images.move_to_end(variant)
            t.plot.create_image(x,y+height/2-15,anchor="s",image=self.edge_images[variant],tags="split-photo")
        if amount>.6:
            t.plot.create_text(x,y+height/2-9,text=item.path.name,fill="#153e37",
                               width=width-6,font="TkSmallCaptionFont")

    def capture_layout(self):
        t = self.t
        if not t.flow.allow_motion or not t.flow.smooth_scrolling or t.layer.get() not in t.shoot_views:
            return []
        before = []
        opening = self.gaps.get(self.cut,0) if self.mode=="split" and self.target else 0
        for box,members in t.painted_shoots:
            if opening and t.routes[next(iter(members))][1]==self.target:
                # Start from the two edges already on screen when the user confirmed.
                left,right,top = box
                cut_left,cut_right = self.cut_edges(self.cut,opening,box)
                later = {item.path for item in dict(self.desk.groups)[self.target][self.cut:]}
                parts = [[],[]]
                for i in members:
                    parts[t.items[i].path in later].append(i)
                before.extend([((left,cut_left,top),parts[0]),((cut_right,right,top),parts[1])])
            else:
                before.append((box,members))
        return before

    def settle(self,before):
        if not before:
            return
        owner = {i:box for box,members in before for i in members}
        for dest,members in self.t.painted_shoots:
            origins = {}
            for i in members:
                origins.setdefault(owner.get(i,dest),set()).add(i)
            if any(box!=dest for box in origins):
                self.origins[members[0]] = origins
        if not self.origins:
            return
        self.settle_view = self.t.viewport(),self.t.bounds
        def frame(f):
            self.progress = f
            if f==1:
                self.origins.clear()
            self.t.draw()
        frame(0)
        self.motion.move((0,),(1,),frame,True,duration=.39)

    def display_parts(self,cluster,dest):
        origins = self.origins.get(cluster[0])
        if not origins:
            return [(dest,cluster)]
        if self.settle_view!=(self.t.viewport(),self.t.bounds):
            self.origins.clear()
            return [(dest,cluster)]
        return [(tuple(a+(b-a)*self.progress for a,b in zip(box,dest)),members)
                for box,members in origins.items()]

    def apply(self):
        if not self.target or self.desk.busy:
            return
        d = self.desk
        dest = self.target
        i = next(i for i,(n,_) in enumerate(d.groups) if n==dest)
        before = self.capture_layout()
        d.history.record(d.groups,d.map.destination)
        if self.mode=="merge":
            sources = {j for j,(n,_) in enumerate(d.groups) if n in self.selected and j!=i}
            i = combine_shoots(d.groups,i,sources)
        else:
            name,files = d.groups[i]
            other = split_name(name,d.map.destinations)
            d.groups[i:i+1] = [(name,files[:self.cut]),(other,files[self.cut:])]
            i += 1
        self.reset()
        d.refresh()
        d.select_group(i)
        self.settle(before)
        self.t.plot.focus_set()
