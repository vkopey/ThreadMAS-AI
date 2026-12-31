# -*- coding: utf-8 -*-

from math import tan, pi
import cadquery as cq

T=tan(30*pi/180) # нахил бокової поверхні різьби з кутом профілю 60 градусів

def run(p, name='my'):

    # ширина плоского дна западини: на середньому діаметрі западина займає пів кроку
    wn=p.p_n/2-2*(p.d2_n-p.d1_n)*T # ніпель
    wm=p.p_m/2-2*(p.d_m-p.d2_m)*T # муфта
    if wn<=0 or wm<=0:
        raise ValueError("западина різьби загострюється раніше, ніж досягає d1_n або d_m; "
                         "перевірте d1_n, d2_n, d2_m, d_m і крок")

    # заготовка ніпеля
    result = (cq.Workplane("XY")
            .hLine(p.dn)
            .vLine(p.l4n)
            .hLine(-p.dn)
            .close()
            .extrude(1)
    )

    # точіння ніпеля
    result7= (cq.Workplane("XY")
            .hLine(p.dn-p.d_n)
            .vLine(p.l1n-p.l2n)
            .hLine(-(p.dn-p.d_n))
            .close()
            .extrude(1)
            .translate((p.d_n,0,0))
    )

    result=result.cut(result7)

    # зарізьбова канавка
    result2 = (cq.Workplane("XY")
            .hLine(p.dn-p.d1n)
            .vLine(p.l2n)
            .hLine(-(p.dn-p.d1n))
            .close()
            .extrude(2)
            .edges("|Z")
            .edges("<X")
            .fillet(p.r3n)
            .translate((p.d1n,p.l1n-p.l2n,0))

    )
    result=result.cut(result2)

    # профіль різьби ніпеля з радіусами r_n у корені западини
    result3 = (cq.Workplane("XY")
            .lineTo(3, -3*T)
            .lineTo(3, wn+3*T)
            .lineTo(0, wn)
            .close()
            .extrude(2)
            .edges("|Z")
            .edges("<X")
            .fillet(p.r_n)
            .translate((p.d1_n,0,0))
    )
    #show_object(result3)

    # точіння різьби ніпеля. Останній прохід виходить у канавку, інакше при деяких l1n
    # недорізаний виток ніпеля врізається у виток муфти
    y=0
    while y<p.l1n-p.l2n+p.p_n:
        result=result.cut(result3.translate((0,y,0)))
        # Виток під цим проходом, робочу поверхню якого зрізала канавка, не несе навантаження.
        # Інакше його залишок (від сотих мм) зливається з муфтою, і напруження стрибком падає.
        if y>p.l1n-p.l2n:
            result=result.cut(result3.translate((0,y-0.05,0)))
        y+=p.p_n

    # заготовка муфти
    result4 = (cq.Workplane("XY")
            .hLine(p.dm-p.d1_m)
            .vLine(p.lm-0.1)
            .hLine(-(p.dm-p.d1_m))
            .close()
            .extrude(1)
            .translate((0,-(p.lm-p.l1n),0))
    )

    # розточування муфти
    result6 = (cq.Workplane("XY")
            .hLine(p.d1m-p.d1_m)
            .vLine(11+1)
            .hLine(-(p.d1m-p.d1_m))
            .close()
            .extrude(1)
            .edges("|Z")
            .edges(">X")
            .edges("<Y")
            .chamfer(1,2)
            .translate((0,p.l1n-11-1,0))

    )
    result4 = (result4.cut(result6)
            .edges("|Z")
            .edges(">Y")
            .chamfer(1)
            .translate((p.d1_m,0,0))
    )

    # профіль різьби муфти
    result5 = (cq.Workplane("XY")
            .lineTo(-3, -3*T)
            .lineTo(-3, wm+3*T)
            .lineTo(0, wm)
            .close()
            .extrude(2)
            .translate((p.d_m,0,0))
    )
    #show_object(result5)

    # точіння різьби муфти
    # Зміщення муфти, за якого робочі бокові поверхні витків перекриваються на 1/60 мм
    # (як у початковій програмі), тому ніпель і муфта - одне тіло, якщо витки зачіпляються (d_n>d1_m)
    yy=p.p_n-wm-(p.d_m-p.d1_n)*T-1/60
    y=yy
    while y<p.l1n:
        result4=result4.cut(result5.translate((0,y,0)))
        y+=p.p_m
    y=yy
    while y>-(p.lm-p.l1n-p.p_m):
        result4=result4.cut(result5.translate((0,y,0)))
        y-=p.p_m

    # усе разом
    result=result.union(result4)
    #show_object(result.section())
    cq.exporters.export(result.section(), name+".dxf")

if __name__=="__main__":
    import gost13877 as p
    #p.r3n=1.6
    #p.dm=19
    run(p)