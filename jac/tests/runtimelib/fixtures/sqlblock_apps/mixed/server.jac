"""Native demand/lead fixtures. No sleeps, waits, fake SQL, or business writes."""
node Heavy { has key: str, units: int, unit_cents: int; }
node LaterB { has key: str, tax_bps: int; }
node LaterC { has key: str, shipping_cents: int; }
node Review { has key: str, amount: int; }
edge HeavyLink {}
edge LaterBLink {}
edge LaterCLink {}
edge ReviewStart {}
edge ReviewNext {}

walker NearOnly {
    can read with Root entry {
        a = [->:HeavyLink:->[?:Heavy]];
        subtotal = 0;
        for line in a { subtotal += line.units * line.unit_cents; }
        report {"heavy_count": len(a), "subtotal_cents": subtotal};
    }
}

walker MixedInvoice {
    can read with Root entry {
        a = [->:HeavyLink:->[?:Heavy]];
        b = [->:LaterBLink:->[?:LaterB]];
        c = [->:LaterCLink:->[?:LaterC]];
        subtotal = 0;
        tax = 0;
        shipping = 0;
        for line in a { subtotal += line.units * line.unit_cents; }
        for rule in b { tax += rule.tax_bps; }
        for rule in c { shipping += rule.shipping_cents; }
        report {"heavy_count": len(a), "later_b_count": len(b), "later_c_count": len(c),
                "subtotal_cents": subtotal, "tax_basis_points": tax,
                "shipping_cents": shipping, "total_cents": subtotal + (subtotal * tax) // 10000 + shipping};
    }
}

walker DecayReview {
    has max_reviews: int = 64,
        _visited: int = 0, _total: int = 0, _entry_total: int = 0;
    can start with Root entry {
        a = [->:HeavyLink:->[?:Heavy]];
        b = [->:LaterBLink:->[?:LaterB]];
        c = [->:LaterCLink:->[?:LaterC]];
        for line in a { self._entry_total += line.units * line.unit_cents; }
        for rule in b { self._entry_total += rule.tax_bps; }
        for rule in c { self._entry_total += rule.shipping_cents; }
        report self._entry_total;
        visit [->:ReviewStart:->[?:Review]];
    }
    can step with Review entry {
        self._visited += 1;
        self._total += here.amount;
        report self._total;
        if self._visited >= self.max_reviews { disengage; }
        visit [->:ReviewNext:->[?:Review]];
    }
}

import from native_seed { import_graph, inspect_graph }
walker SuiteRoot {
    can identify with Root entry { report jid(root); }
}
walker SuiteImport {
    has roots: dict;
    can load with Root entry {
        report import_graph({"Heavy": Heavy, "LaterB": LaterB, "LaterC": LaterC, "Review": Review},
                            {"HeavyLink": HeavyLink, "LaterBLink": LaterBLink, "LaterCLink": LaterCLink,
                             "ReviewStart": ReviewStart, "ReviewNext": ReviewNext}, self.roots);
    }
}
walker SuiteInspect {
    has mapping: dict;
    can inspect with Root entry { report inspect_graph(self.mapping); }
}
