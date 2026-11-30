"""Real renderer, file syscalls under strace, independent XLSX reader.

Run in disposable CI only; working directory and TMPDIR are empty.
"""
import io,os,signal,sys,multiprocessing as mp,time,resource
from pathlib import Path
from backend.app.data.export import original,typed,ExportLimit
from backend.app.data.xlsx_export import render
from openpyxl import load_workbook

def report():
    c=original()
    c["columns"]=[{"key":"number","label":"Номер","width":21,"format":"auto"},
        {"key":"plan","label":"План","width":22,"format":"auto"},
        {"key":"quantity","label":"Тираж","width":16,"format":"auto"}]
    c["groups"]=["number"]
    return {"config":c,"rows":[{"id":str(i),"cells":{"number":typed(f"{i:09d}"),"plan":typed("=HYPERLINK(\"https://example.invalid\")" if i==0 else "дек"),"quantity":typed("205","number")}} for i in range(2000)]}

def child(pipe):
    # Real ZIP member writes have begun before SIGKILL. Hook the output
    # buffer only to synchronize the signal, not to simulate file behaviour.
    from backend.app.data import xlsx_export
    old=xlsx_export.BoundedBytesIO.write
    sent=False
    def pause(self,data):
        nonlocal sent
        n=old(self,data)
        if not sent and self.tell()>1024:
            sent=True;pipe.send(True);time.sleep(60)
        return n
    xlsx_export.BoundedBytesIO.write=pause
    render(report())

def main():
    before=set(Path.cwd().iterdir())
    sys.addaudithook(lambda event,args: (
        (_ for _ in ()).throw(AssertionError("unexpected file write"))
        if event=="open" and (args[2]&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)) else None))
    # File descriptor opens for multiprocessing machinery are covered by strace
    # as well; fork avoids spawn writing Python bytecode or runtime artifacts.
    data=render(report())
    b=load_workbook(io.BytesIO(data))
    try:
        assert b.active.max_row==2001
        assert b.active["A2"].value=="000000000"
        assert b.active["B2"].data_type=="s"
        assert b.active["C2"].value==205
        assert b.active.column_dimensions["A"].width==21
    finally:b.close()
    try:
        r=report();r["rows"][0]["cells"]["plan"]=typed("a"*40000);render(r)
    except ExportLimit:pass
    else:raise AssertionError("oversized cell accepted")
    ctx=mp.get_context("fork")
    rx,tx=ctx.Pipe(duplex=False)
    p=ctx.Process(target=child,args=(tx,))
    p.start();tx.close()
    try:
        assert rx.poll(10) and rx.recv()
        p.kill();p.join(10)
        assert p.exitcode==-signal.SIGKILL
    finally:
        if p.is_alive():p.kill();p.join()
        rx.close()
    assert set(Path.cwd().iterdir())==before
    assert not list(Path(os.environ["TMPDIR"]).iterdir())
    print("EXPORT_RAM_RENDER_ERROR_SIGKILL_OK",len(data),resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
if __name__=="__main__":main()
