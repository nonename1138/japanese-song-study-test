"""Conservative, whole-song choice of a fixed reading rail (all rects x,y,w,h)."""
import math
from pathlib import Path

# Shared bounds, not a solid overlay. The upper table may cross the midpoint.
# Room to breathe below, and the left/right candidates have symmetric margins.
ANCHORS = {
    "left-bottom": (.025, .38, .62, .585),
    "centre-bottom": (.19, .38, .62, .585),
    "right-bottom": (.355, .38, .62, .585),
}


def _area(box):
    return max(0., box[2]) * max(0., box[3])


def _inter(a, b):
    return (max(0., min(a[0]+a[2], b[0]+b[2])-max(a[0], b[0])) *
            max(0., min(a[1]+a[3], b[1]+b[3])-max(a[1], b[1])))


def _dedup(boxes):
    kept = []
    for box in sorted(boxes, key=_area, reverse=True):
        area = _area(box)
        if area and not any(_inter(box, prev) >= .62 * min(_area(prev), area)
                            for prev in kept):
            kept.append(box)
    return kept


def _severity(subjects, focus, cards):
    # Two cards in the same state do not overlap. Do not count the empty
    # half of a reservation as covering a face, or extrapolate a tiny face.
    def cover(rect):
        return min(1., sum(_inter(rect, card) for card in cards) / max(1e-9, _area(rect)))
    risks = [min(1., max(0., (cover(f)-.30)/.62)) *
             min(1., math.sqrt(_area(f)/.009)) for f in subjects]
    largest = max(risks, default=0.)
    crowd = min(1.5, largest + .55*(sum(risks)-largest))
    # An independently concentrated, persistent main action may count even
    # with no frontal faces. Mere dark/light areas never compete for score.
    focus_cost = 0. if focus is None else min(1., max(0., (cover(focus)-.40)/.54))
    return max(crowd, focus_cost)


def choose_anchor(face_frames, focus_frames=None, *, footprints=None):
    """Return one anchor for the whole song. Insufficient evidence means left.

    face_frames[i] is a list of face boxes; focus_frames[i] is an optional
    very confident main-action box. footprints[name] contains card states,
    each a list of actual non-overlapping table boxes, for the given lesson.
    """
    faces = [_dedup(f) for f in face_frames]
    if not faces:
        return "left-bottom"
    focus = list(focus_frames) if focus_frames is not None else []
    metrics = {}
    for name, box in ANCHORS.items():
        states = (footprints or {}).get(name) or [[box]]
        harm = []
        for i, frame in enumerate(faces):
            values = sorted(_severity(frame, focus[i] if i < len(focus) else None, s) for s in states)
            # Typical cards have more say than a single extraordinarily wide card.
            harm.append(.75*sum(values)/len(values) + .25*values[int((len(values)-1)*.8)])
        metrics[name] = (sum(harm)/len(harm), sum(v >= .52 for v in harm)/len(harm))
    left, persistence = metrics["left-bottom"]
    if left < .54 or persistence < .55:
        return "left-bottom"
    # For comparable safe alternatives choose another side rail, not a
    # centered composition that gives up the predictable left reading edge.
    right, centre = metrics["right-bottom"][0], metrics["centre-bottom"][0]
    alt = "right-bottom" if right <= centre+.04 else "centre-bottom"
    other = metrics[alt][0]
    if left-other < .24 or other > .72*left:
        return "left-bottom"
    return alt


def _lesson_footprints(lesson, width, height, arrangement, still):
    """Estimate occupied *ink rectangles*, using the same layout and XY as the painter."""
    if not lesson:
        return None
    from video_cards import _card_xy, _overlay_geometry, plan_cards, stacked_events
    plan = plan_cards(lesson, width=width, height=height, transparent=True,
                      overlay_box=ANCHORS["left-bottom"], arrangement=arrangement,
                      static_poster=still)
    mode = plan.report["selectedMode"]
    active = [i for i, ok in enumerate(plan.timed) if ok]
    if not active:
        return None
    def sampled(items):
        return (items if len(items) <= 20 else
                [items[round(j*(len(items)-1)/19)] for j in range(20)])
    if mode == "stacked":
        # Score exactly the current/upcoming states that will be displayed.
        pairs = sampled([pair for _, pair in stacked_events(lesson["lines"], plan.timed)])
    elif mode == "single":
        pairs = [(i,None) for i in sampled(active)]
    else:
        # Explicit legacy horizontal mode retains its own companion policy.
        sample=set(sampled(active))
        past=[None,None]
        pairs=[]
        for i in active:
            side=i%2
            if i in sample:
                following=next((j for j in active if j>i and j%2!=side),None)
                other=(following if following == i+1 or past[1-side] is None else past[1-side])
                pairs.append((i,other))
            past[side]=i
    footprints = {}
    for name, box in ANCHORS.items():
        geom = _overlay_geometry(width,height,box,mode)
        states = []
        for pair in pairs:
            cards = []
            for s, i in enumerate(pair):
                if i is None:
                    continue
                pane, high = plan.widths[i], plan.layouts[i][1][-1]
                x,y = _card_xy(width,geom,s,pane,high,mode)
                cards.append((x/width,y/height,pane/width,high/height))
            states.append(cards)
        footprints[name] = states
    return footprints


def _dominant_focus(frame, other, cv, np, *, still):
    """Return a focal box only for a highly concentrated source, never a busy background."""
    thumb = cv.GaussianBlur(cv.resize(frame,(96,64),interpolation=cv.INTER_AREA),(5,5),0)
    if still:
        # Static art: an isolated large foreground on a quiet backdrop can
        # stand in for a subject. Reject textured borders and multi-object art.
        edge = np.concatenate((thumb[0],thumb[-1],thumb[:,0],thumb[:,-1]))
        ref = np.median(edge,axis=0)
        if np.percentile(np.max(np.abs(edge-ref),axis=1),80) > 24:
            return None
        values = np.max(np.abs(thumb.astype(float)-ref),axis=2)
        threshold = 58
    else:
        if other is None:
            return None
        second = cv.GaussianBlur(cv.resize(other,(96,64),interpolation=cv.INTER_AREA),(5,5),0)
        values = np.max(cv.absdiff(thumb,second),axis=2)
        threshold = 19
    mask = np.uint8(values>threshold)
    occupied = float(mask.mean())
    if not (.025 <= occupied <= .26):
        return None
    mask = cv.morphologyEx(mask,cv.MORPH_CLOSE,np.ones((3,3),np.uint8))
    count,labels,stats,_ = cv.connectedComponentsWithStats(mask)
    if count < 2:
        return None
    k = 1+int(np.argmax(stats[1:,4]))
    x,y,w,h,area = (int(v) for v in stats[k])
    if area/max(1,int(mask.sum())) < .72 or area/(w*h) < .47 or w*h/(96*64) > .32:
        return None
    return (x/96,y/64,w/96,h/64)


def select_overlay_box(media,width,height,duration,*,lesson,arrangement,still,fit_poster):
    try:
        import cv2 as cv
        import numpy as np
    except ImportError:
        return ANCHORS["left-bottom"]
    cascade_dir = getattr(getattr(cv,"data",None),"haarcascades",None)
    cascades = []
    if cascade_dir:
        for name in ("haarcascade_frontalface_default.xml","haarcascade_profileface.xml"):
            path = Path(cascade_dir)/name
            if path.is_file():
                model = cv.CascadeClassifier(str(path))
                if not model.empty():
                    cascades.append(model)
    cap = None
    faces, focus = [], []
    try:
        if still:
            with fit_poster(media,width,height) as p:
                image = cv.cvtColor(np.asarray(p),cv.COLOR_RGB2BGR)
        else:
            cap = cv.VideoCapture(str(media))
            if not cap.isOpened():
                return ANCHORS["left-bottom"]
        for frac in ((.5,) if still else (.06,.20,.34,.48,.62,.76,.90)):
            other = None
            if not still:
                t = max(0.,duration*frac)
                cap.set(cv.CAP_PROP_POS_MSEC,t*1000)
                ok,image = cap.read()
                if not ok:
                    continue
                cap.set(cv.CAP_PROP_POS_MSEC,(t+.18)*1000)
                ok,other = cap.read()
                if not ok:
                    other = None
            ih,iw = image.shape[:2]
            scale = min(1.,720/max(iw,ih))
            gray = cv.cvtColor(cv.resize(image,(max(1,round(iw*scale)),max(1,round(ih*scale))),
                                        interpolation=cv.INTER_AREA),cv.COLOR_BGR2GRAY)
            dh,dw = gray.shape[:2]
            detections = []
            for detector in cascades:
                for x,y,w,h in detector.detectMultiScale(gray,1.1,5,minSize=(24,24)):
                    detections.append((x/dw,y/dh,w/dw,h/dh))
            faces.append(detections)
            focus.append(_dominant_focus(image,other,cv,np,still=still))
    finally:
        if cap is not None:
            cap.release()
    # A corrupt/short decode is not evidence of a persistent MV composition.
    if (not still and len(faces) < 4) or (not any(faces) and not any(f is not None for f in focus)):
        return ANCHORS["left-bottom"]
    footprints = _lesson_footprints(lesson,width,height,arrangement,still)
    return ANCHORS[choose_anchor(faces,focus,footprints=footprints)]
