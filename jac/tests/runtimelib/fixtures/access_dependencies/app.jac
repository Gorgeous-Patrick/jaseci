node Document { has key: int, title: str, latest: int; }
node Version { has key: int, document: int, body_key: int; }
node Body { has key: int, contents: str; }
node Restriction { has document: int, label: str; }
node Block { has address: str, expiry: str; }
edge HasVersion {}
edge HasBody {}
walker ReadDocument {
    has key: int, address: str, title: str,
        document_key: int = -1, latest: int = -1, body_key: int = -1,
        selected_version: int = -1, select_only: bool = False, result: dict = {};
    can start with Root entry {
        documents = [-->[?:Document, key == self.key, title == self.title]];
        if not documents { raise ValueError("Missing document"); }
        visit [documents[0]];
    }
    can document with Document entry {
        self.document_key = here.key;
        self.latest = here.latest;
        restrictions = [root-->[?:Restriction, document == self.document_key]];
        for restriction in restrictions { label = restriction.label; }
        blocks = [root-->[?:Block, address == self.address]];
        for block in blocks { expiry = block.expiry; }
        versions = [here->:HasVersion:->[?:Version, key == self.latest, document == self.document_key]];
        if not versions { raise ValueError("Missing version"); }
        visit [versions[0]];
    }
    can version with Version entry {
        self.selected_version = here.key;
        self.body_key = here.body_key;
        bodies = [here->:HasBody:->[?:Body, key == self.body_key]];
        if not bodies { raise ValueError("Missing body"); }
        visit [bodies[0]];
    }
    can body with Body entry {
        if not self.select_only {
            self.result = {"document": self.document_key, "version": self.selected_version,
                "body": self.body_key, "contents": here.contents};
        }
    }
    can finish with Root exit { report None if self.select_only else self.result; }
}
