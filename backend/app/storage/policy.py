"""Typed host resource controls shared with independent preflight."""
from .catalog import MIB,TEMPORARY_POOL
from .host import GIB
DEFAULT={"reserve_gib":5,"temp_pool_mib":TEMPORARY_POOL//MIB,"log_mib":10,"log_files":3}

def validate(value):
    if type(value) is not dict or set(value)!=set(DEFAULT):raise ValueError("storage policy fields")
    limits={"reserve_gib":(5,1024),"temp_pool_mib":(32,512),"log_mib":(1,10),"log_files":(1,3)}
    for k,(lo,hi) in limits.items():
        if type(value[k]) is not int or not lo<=value[k]<=hi:raise ValueError("storage policy range")
    return dict(value)

def reserve_for(total,policy):
    return max(policy["reserve_gib"]*GIB,(total+9)//10)
