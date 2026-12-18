"""Run from the root of an installed TruNego project."""
if __name__=="__main__":
    import threading, webbrowser, uvicorn
    from quickmatch.server import app
    threading.Timer(1.6,webbrowser.open,args=["http://127.0.0.1:8011/"]).start()
    uvicorn.run(app,host="127.0.0.1",port=8011,access_log=False)
