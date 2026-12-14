impl VisibleFolderTree.walk {
    cur_id = jid(here);
    if not self.start_id {
        self.start_id = cur_id;
        self.depths[cur_id] = 0;
        self.paths[cur_id] = here.name;
    }
    depth = self.depths.get(cur_id, 0);
    path = self.paths.get(cur_id, here.name);
    self.entries.append(
        FolderTreeEntry(id=cur_id, name=here.name, depth=depth, path=path)
    );
    children = [here ->:Contains:->[?:Folder, trashed == False]];
    for child in children {
        child_id = jid(child);
        self.depths[child_id] = depth + 1;
        self.paths[child_id] = path + "/" + child.name;
    }
    visit children;
}

impl VisibleFolderTree.done {
    if jid(here) == self.start_id {
        self.entries.sort(key=lambda (e: FolderTreeEntry) { e.path; });
        report FolderTreeView(id=self.start_id, entries=self.entries);
    }
}
