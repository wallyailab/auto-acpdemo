from runtime import *
def setup():
    s=Path('credentials.py').read_text()
    for key,val in d.ip.items():s=s.replace('__'+key+'__',val)
    master('python3 -',s.encode())
if __name__=='__main__':setup()
