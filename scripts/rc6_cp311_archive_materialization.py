"""Private exact CP311 runtime materialization, never an installer or launcher.

The archive bytes, literal layout and canonical inventory must be independently
pinned by a caller. The shared scanner writes only approved members. A fresh
0700 root contains exactly the verified python/ baseline, with site/ ABSENT.
The separate wheel materializer owns exclusive site/ creation; the full
runtime/wheel comparison and independent custody are later steps.
Returned local paths are private, never public logs or release evidence.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat

from scripts import rc6_control_python_root as private_python
from scripts import rc6_cp311_archive_inventory as archive


class MaterializationHold(ValueError):
    """Fixed reason only; no untrusted paths or content."""


def require(ok, reason):
    if not ok:
        raise MaterializationHold("CONTROL_CP311_MATERIALIZATION_" + reason)


def _identity(info):
    return info.st_dev,info.st_ino


def _own(info):
    return info.st_uid==os.geteuid() and info.st_gid==os.getegid()


class _Stage:
    def __init__(self,parent_fd,name,expected):
        self.parent_fd=parent_fd
        self.name=name
        self.expected=expected
        self.parent_identity=_identity(os.fstat(parent_fd))
        self.created=False
        self.root_fd=None
        self.dirs={}
        self.files={}

    def create(self):
        os.mkdir(self.name,0o700,dir_fd=self.parent_fd)
        self.created=True
        info=os.stat(self.name,dir_fd=self.parent_fd,follow_symlinks=False)
        require(stat.S_ISDIR(info.st_mode) and _own(info) and stat.S_IMODE(info.st_mode)==0o700,"STAGE_DIRECTORY")
        self.dirs[""]=_identity(info)
        self.root_fd=os.open(self.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=self.parent_fd)
        self._named_root()
        self._mkdir("python")
        for name,row in sorted(self.expected.items(),key=lambda item:(item[0].count("/"),item[0])):
            if row["type"]=="dir":
                self._mkdir("python/"+name)

    def _named_root(self):
        require(self.root_fd is not None and "" in self.dirs,"STAGE_IDENTITY")
        parent=os.fstat(self.parent_fd)
        root=os.fstat(self.root_fd)
        named=os.stat(self.name,dir_fd=self.parent_fd,follow_symlinks=False)
        require(_identity(parent)==self.parent_identity and _own(parent) and stat.S_IMODE(parent.st_mode)==0o700
                and _identity(root)==self.dirs[""]==_identity(named)
                and stat.S_ISDIR(root.st_mode) and _own(root) and stat.S_IMODE(root.st_mode)==0o700
                and stat.S_ISDIR(named.st_mode) and _own(named),"STAGE_IDENTITY")

    @contextmanager
    def _directory(self,relative):
        self._named_root()
        fd=os.dup(self.root_fd)
        try:
            walked=""
            for part in relative.split("/") if relative else ():
                walked=walked+"/"+part if walked else part
                child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                os.close(fd)
                fd=child
                info=os.fstat(fd)
                require(self.dirs.get(walked)==_identity(info) and _own(info),"DIRECTORY_IDENTITY")
            yield fd
        finally:
            os.close(fd)

    def _mkdir(self,relative):
        parent,_,name=relative.rpartition("/")
        with self._directory(parent) as fd:
            os.mkdir(name,0o700,dir_fd=fd)
            info=os.stat(name,dir_fd=fd,follow_symlinks=False)
            require(stat.S_ISDIR(info.st_mode) and _own(info),"DIRECTORY_CREATE")
            self.dirs[relative]=_identity(info)
            require(stat.S_IMODE(info.st_mode)==0o700,"DIRECTORY_MODE")

    @contextmanager
    def member(self,name,row):
        expected=self.expected.get(name)
        require(type(expected) is dict and expected["type"]==row["type"],"UNAPPROVED_MEMBER")
        if row["type"]!="file":
            require(expected==row,"MEMBER_METADATA")
            # Directories already exist; links deferred until every byte and
            # the entire approved graph match the authenticated archive.
            yield None
            return
        require(row=={key:value for key,value in expected.items() if key!="sha256"},"MEMBER_METADATA")
        relative="python/"+name
        parent,_,leaf=relative.rpartition("/")
        with self._directory(parent) as fd:
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC
            file_fd=os.open(leaf,flags,0o600,dir_fd=fd)
            with os.fdopen(file_fd,"wb") as stream:
                info=os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and _own(info) and info.st_nlink==1,"FILE_CREATE")
                self.files[relative]=(_identity(info),"file")
                require(stat.S_IMODE(info.st_mode)==0o600,"FILE_MODE")
                yield stream.write
                require(expected==row,"MEMBER_DIGEST")
                stream.flush()
                os.fchmod(stream.fileno(),expected["mode"])
                end=os.fstat(stream.fileno())
                require(_identity(end)==_identity(info) and end.st_size==expected["size"]
                        and stat.S_IMODE(end.st_mode)==expected["mode"],"FILE_IDENTITY")
            require(_identity(os.stat(leaf,dir_fd=fd,follow_symlinks=False))==_identity(info),"FILE_IDENTITY")

    def finish(self):
        for name,row in sorted(self.expected.items()):
            if row["type"]!="link":
                continue
            relative="python/"+name
            parent,_,leaf=relative.rpartition("/")
            with self._directory(parent) as fd:
                os.symlink(row["target"],leaf,dir_fd=fd)
                info=os.stat(leaf,dir_fd=fd,follow_symlinks=False)
                require(stat.S_ISLNK(info.st_mode) and _own(info),"LINK_CREATE")
                self.files[relative]=(_identity(info),"link")
                require(os.readlink(leaf,dir_fd=fd)==row["target"],"LINK_TARGET")
        for name,row in sorted(self.expected.items(),key=lambda item:(-item[0].count("/"),item[0])):
            if row["type"]=="dir":
                with self._directory("python/"+name) as fd:
                    os.fchmod(fd,row["mode"])
        with self._directory("python") as fd:
            require(stat.S_IMODE(os.fstat(fd).st_mode)==0o700,"RUNTIME_ROOT_MODE")
            recheck=private_python._measure_tree(fd,self.expected,runtime=True)
            recheck()
        # Handoff contract: site/ must not exist, even as an empty directory.
        # The separate exact wheel materializer performs its own exclusive mkdir.
        private_python.wheelhouse._exact_entries(self.root_fd,{"python"})
        self._named_root()

    def cleanup(self):
        if not self.created:
            return
        # Never recurse over unknown entries or restore/delete a replacement
        # path. Only exact created inode identities may be changed.
        self._named_root()
        for name in sorted(self.dirs,key=lambda path:(path.count("/"),path)):
            with self._directory(name) as fd:
                os.fchmod(fd,0o700)
        for relative,(identity,kind) in self.files.items():
            parent,_,leaf=relative.rpartition("/")
            with self._directory(parent) as fd:
                info=os.stat(leaf,dir_fd=fd,follow_symlinks=False)
                require(_identity(info)==identity and _own(info)
                        and (stat.S_ISREG(info.st_mode) and info.st_nlink==1 if kind=="file" else stat.S_ISLNK(info.st_mode)),
                        "DISPOSAL_IDENTITY")
                os.unlink(leaf,dir_fd=fd)
        for relative in sorted((name for name in self.dirs if name),key=lambda path:(-path.count("/"),path)):
            parent,_,leaf=relative.rpartition("/")
            with self._directory(parent) as fd:
                info=os.stat(leaf,dir_fd=fd,follow_symlinks=False)
                require(_identity(info)==self.dirs[relative] and stat.S_ISDIR(info.st_mode) and _own(info),
                        "DISPOSAL_IDENTITY")
                os.rmdir(leaf,dir_fd=fd)
        self._named_root()
        os.rmdir(self.name,dir_fd=self.parent_fd)

    def close(self):
        if self.root_fd is not None:
            os.close(self.root_fd)
            self.root_fd=None


def materialize_private_runtime(*,asset_path,expected_asset_sha256,expected_asset_size,
                                layout_json,expected_layout_sha256,approved_inventory_bytes,
                                expected_inventory_sha256,destination_root):
    """Materialize exactly the approved runtime into a new private root.

    No inventory approval is inferred from an archive scan; no wheel overlay
    is installed here, no downloaded interpreter or script is ever invoked.
    """
    try:
        expected=private_python._inventory(approved_inventory_bytes,expected_inventory_sha256,expected_asset_sha256)
        canonical=archive._canonical({"schema":private_python.SCHEMA,"python":private_python.wheelhouse.TARGET_PYTHON,
            "platform":"linux-x86_64","abi":private_python.ABI,"asset_sha256":expected_asset_sha256,"entries":expected})
        require(canonical==approved_inventory_bytes,"CANONICAL_APPROVED_INVENTORY")
        layout=archive._layout(layout_json,expected_layout_sha256)
        target=Path(destination_root).absolute()
        parent=target.parent
        require(target.name not in {"",".",".."} and private_python._path(target.name)
                and parent.resolve(strict=True)==parent,"DESTINATION_PATH")
        with private_python.wheelhouse._directory(parent) as parent_fd:
            info=os.fstat(parent_fd)
            require(_own(info) and stat.S_IMODE(info.st_mode)==0o700
                    and _identity(info)==_identity(parent.lstat()),"DESTINATION_PARENT")
            stage=_Stage(parent_fd,target.name,expected)
            try:
                stage.create()
                measured,excluded,expanded=archive._read_pinned_archive(asset_path=asset_path,
                    expected_asset_sha256=expected_asset_sha256,expected_asset_size=expected_asset_size,
                    layout=layout,member_sink=stage.member)
                require(measured==expected,"APPROVED_INVENTORY_MISMATCH")
                stage.finish()
                require(_identity(parent.lstat())==_identity(info)
                        and _identity(target.lstat())==stage.dirs[""],"DESTINATION_DRIFT")
            except BaseException:
                try:
                    stage.cleanup()
                except Exception:
                    raise MaterializationHold("CONTROL_CP311_MATERIALIZATION_DISPOSAL_REQUIRED") from None
                raise
            finally:
                stage.close()
        return {"schema":"rc6.cp311-private-runtime-materialization.v1",
                "status":"LOCAL_PINNED_RUNTIME_MATERIALIZATION_MATCH_ONLY",
                "local_private_root":str(target),"inventory_sha256":expected_inventory_sha256,
                "asset_sha256":expected_asset_sha256,"asset_size":expected_asset_size,
                "layout_sha256":expected_layout_sha256,"runtime_entries":len(expected),
                "excluded_entries":len(excluded),"expanded_tar_bytes":expanded,
                "runtime_inventory_content_match":True,"static_runtime_headers_match":True,
                "wheel_overlay_materialized":False,"full_private_root_verified":False,
                "trusted_asset_provenance":"NO_VERIFICADO","trusted_inventory_provenance":"NO_VERIFICADO",
                "dynamic_linkage":"NO_VERIFICADO","execution_performed":False,
                "runtime_verified":False,"installation_verified":False,"physical_custody_certified":False,
                "artifact_admission":False,"release_authority":False,"automatic_go":False}
    except MaterializationHold:
        raise
    except Exception:
        raise MaterializationHold("CONTROL_CP311_MATERIALIZATION_UNVERIFIED") from None
