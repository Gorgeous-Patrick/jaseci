node Folder {
    has name: str = "";
    has created_at: str = "";
    has updated_at: str = "";
    has trashed: bool = False;
}

edge Contains {}

obj FolderTreeEntry {
    has id: str = "",
        name: str = "",
        depth: int = 0,
        path: str = "";
}

obj FolderTreeView {
    has id: str = "",
        entries: list[FolderTreeEntry] = [];
}

walker VisibleFolderTree {
    has start_id: str = "",
        entries: list[FolderTreeEntry] = [],
        depths: dict[str, int] = {},
        paths: dict[str, str] = {},
        reports: list[FolderTreeView] = [];

    can walk with Folder entry;
    can done with Folder exit;
}
