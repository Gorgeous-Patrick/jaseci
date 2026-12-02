node BackgroundItem {
    has value: int = 0;
}
edge BackgroundNext {}

walker BackgroundRead {
    has seen: list[int] = [];
    can read with BackgroundItem entry {
        self.seen = [n.value for n in [here->:BackgroundNext:->[?:BackgroundItem]]];
    }
}

walker BackgroundTraverse {
    has visited: int = 0;
    can read with BackgroundItem entry {
        self.visited += 1;
        report here.value;
        if self.visited >= 32 {
            disengage;
        }
        visit [->:BackgroundNext:->];
    }
}

walker BackgroundFind {
    has target: int = 0,
        found: bool = False;
    can read with BackgroundItem entry {
        if here.value == self.target {
            self.found = True;
            report here.value;
            disengage;
        }
        visit [->:BackgroundNext:->];
    }
}

walker BackgroundSum {
    has total: int = 0;
    can read with BackgroundItem entry {
        self.total += here.value;
        visit [->:BackgroundNext:->];
    }
}

def background_owns(item: object, kind: type) -> bool {
    return isinstance(item, kind) and jid(item) in [jid(n) for n in [root-->]];
}

walker BackgroundTypeRead {
    has target_id: str,
        found: bool = False;
    can read with Root entry {
        item = jobj(self.target_id);
        if not background_owns(item, BackgroundItem) {
            report False;
            return;
        }
        self.found = True;
        report True;
    }
}
