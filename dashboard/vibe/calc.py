"""Isolated Vibe-Trading model worker. Values are supplied explicitly by the user."""
import json
import math
import sys


def calculate(data):
    def value(key,low,high):
        x = data.get(key)
        if type(x) not in (int,float) or not low <= x <= high or not math.isfinite(x):
            raise ValueError(key)
        return float(x)
    if data['kind']=='option':
        from src.quantlib.options import bs_price, bs_greeks
        if data['side'] not in ('call','put'):
            raise ValueError('side')
        args = (value('spot',.0001,1e8),value('strike',.0001,1e8),value('days',1,3650)/365,
                value('rate',-10,100)/100,value('vol',.01,500)/100,data['side'],value('yield',0,100)/100)
        return dict(price=bs_price(*args),**bs_greeks(*args))
    if data['kind']!='dcf':
        raise ValueError('kind')
    from src.quantlib.valuation.dcf import discount_fcff,equity_bridge
    rate = value('discount',.01,100)/100
    growth = value('growth',-30,30)/100
    if rate<=growth:
        raise ValueError('discount')
    flows = [value('f'+str(i),-1e8,1e8) for i in range(1,6)]
    if flows[-1]<=0:
        raise ValueError('terminal')
    # Only the year and FCFF fields enter the discounting formula.
    from types import SimpleNamespace
    years = [SimpleNamespace(year=i,fcff=x) for i,x in enumerate(flows,1)]
    pv = sum(y.present_value for y in discount_fcff(years,wacc_rate=rate,discounting_convention='year_end'))
    terminal = flows[-1]*(1+growth)/(rate-growth)/(1+rate)**5
    equity = equity_bridge(enterprise_value=pv+terminal,total_debt=value('debt',0,1e8),
        cash_and_equivalents=value('cash',0,1e8),minority_interest=value('minority',0,1e8),
        preferred_equity=value('preferred',0,1e8),associate_investments=value('assoc',0,1e8),
        diluted_shares=value('shares',.000001,1e8))
    return dict(explicit=pv,terminal=terminal,price=equity.value_per_share)


if __name__=='__main__':
    try:
        print(json.dumps(calculate(json.load(sys.stdin)),allow_nan=False))
    except (KeyError,ValueError,TypeError,ArithmeticError):
        sys.exit(2)
