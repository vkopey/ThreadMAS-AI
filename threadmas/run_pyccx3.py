# -*- coding: utf-8 -*-
import math
import os
from unittest.mock import patch
import pycalculix as pyc
# шлях до gmsh, ccx, cgx (без пробілів); якщо не задано - шукати в PATH
pyc.environment.GMSH=os.environ.get("THREADMAS_GMSH", "gmsh")
pyc.environment.CCX=os.environ.get("THREADMAS_CCX", "ccx")
pyc.environment.CGX=os.environ.get("THREADMAS_CGX", "cgx")

TOL=1e-3 # точність порівняння координат, мм


def findLine(lines, midpt):
    """Повертає лінію із заданою серединою. Usage:
    findLine(model.lines, (6.5,15)).get_name()
    """
    for l in lines:
        if math.hypot(l.midpt.x-midpt[0], l.midpt.y-midpt[1])<TOL:
            return l
    raise ValueError("не знайдено грань із серединою (%g, %g)" % midpt)

def findArcs(lines, x, radius):
    "Повертає дуги заданого радіуса з центром на заданому x"
    return [l for l in lines if isinstance(l, pyc.geometry.Arc)
            and abs(l.radius-radius)<TOL and abs(l.actr.x-x)<TOL]

def setMeshSize(model, roots, groove, k):
    """Розміри елементів: біля точки - половина найкоротшої з її ліній (0.15...2 мм),
    на западинах різьби r_n/5, у канавці r3n/12. k - множник для перевірки збіжності"""
    size={}
    def limit(line, h):
        for pt in line.points:
            size[pt]=min(size.get(pt, 2.0), h)
    for l in model.lines:
        limit(l, max(l.length()/2, 0.15))
    for l in roots:
        limit(l, l.radius/5)
    for l in groove:
        limit(l, l.radius/12)
    for pt,h in size.items():
        pt.set_esize(h*k)

def readSeqv(filename):
    """Читає з .frd еквівалентні напруження за Мізесом {номер вузла: Па}.
    Засоби pycalculix для цього не підходять: вони зупиняються на блоці ERROR,
    який пише ccx 2.16, і довго обчислюють непотрібні тут величини"""
    seqv={}; stress=False
    with open(filename) as f:
        for l in f:
            if l.startswith(" -4"):
                stress="STRESS" in l
            elif l.startswith(" -3"):
                stress=False
            elif stress and l.startswith(" -1"):
                l=l.rstrip("\n") # -1, номер вузла, 6 чисел по 12 символів
                x,y,z,xy,yz,zx=[float(l[i:i+12]) for i in range(len(l)-72, len(l), 12)]
                seqv[int(l[3:-72])]=math.sqrt(((x-y)**2+(y-z)**2+(z-x)**2)/2
                                              +3*(xy**2+yz**2+zx**2))
    return seqv

def analyze(p, name='my', k=1.0):
    """Розраховує модель name.dxf і повертає словник (напруження в Па, координати в мм):
    root - максимум у западинах різьби ніпеля (дуги r_n),
    groove - максимум на поверхні зарізьбової канавки,
    model - максимум у всій моделі. Він виникає в гострих кутах, де ніпель і муфта
    злиті в одне тіло, тому залежить від сітки і для оцінки міцності не придатний"""
    model = pyc.FeaModel(name) # модель
    model.set_units('mm') # одиниці вимірювання
    importer = pyc.CadImporter(model, fname=name+".dxf", swapxy=False)
    parts = importer.load()
    if len(parts)!=1:
        raise ValueError("ніпель і муфта не з'єднані між собою (частин: %d), "
                         "перевірте радіуси різьби" % len(parts))

    part=parts[0]
    mat = pyc.Material('steel')
    mat.set_mech_props(7800, 2.1e11, 0.3) # властивості матеріалу
    model.set_matl(mat, part)
    model.set_etype('axisym', part) # тип елементів - осесиметричні
    # Трикутні елементи другого порядку: чотирикутні вироджувались біля вузьких щілин
    model.set_eshape('tri', 2)

    roots=findArcs(model.lines, p.d1_n+p.r_n, p.r_n) # западини різьби ніпеля
    groove=findArcs(model.lines, p.d1n+p.r3n, p.r3n) # скруглення зарізьбової канавки
    if not roots or not groove:
        raise ValueError("не знайдено радіусів западин різьби або зарізьбової канавки ніпеля; "
                         "якщо модель побудовано старою версією програми, побудуйте її знову")
    setMeshSize(model, roots, groove, k)
    # створити сітку за допомогою gmsh. pycalculix при цьому шукає для кожної точки
    # геометрії найближчий вузол, що подвоює час розрахунку. Тут вузли точок не потрібні
    # (навантаження задані на лініях), тому на час виклику список точок порожній
    with patch.object(type(part), "points", []):
        model.mesh(2.0*k, 'esize')

    # установити навантаження і граничні умови
    Lfix=findLine(model.lines, ((p.d1_m+p.dm)/2, -(p.lm-p.l1n))).get_name()
    Lpress=findLine(model.lines, (p.dn/2, p.l4n)).get_name()

    model.set_constr('fix',[Lfix],'x')
    model.set_constr('fix',[Lfix],'y')
    model.set_load("press", [Lpress], 10e6) # навантаження

    # створити завдання
    prob = pyc.Problem(model, 'struct')

    def edit_inp(filename):
        "Вимикає друк напружень у .dat: вони не потрібні, а файл великий"
        with open(filename) as f:
            s=f.read()
        with open(filename, "w") as f:
            f.write(s.replace("*EL PRINT,ELSET=EALL\nS\n", ""))

    prob.rfile.load=lambda: None # замість цього - readSeqv
    prob.solve(fn=edit_inp)
    if not prob.solved:
        raise RuntimeError("ccx не створив файл результатів")
    seqv=readSeqv(name+".frd")

    def smax(nodes):
        n=max(nodes, key=lambda n: seqv[n.id])
        s=seqv[n.id]
        if not (math.isfinite(s) and s>0):
            raise RuntimeError("ccx повернув некоректне напруження %r" % s)
        return {"seqv": s, "x": n.x, "y": n.y}

    # дно канавки - пряма між скругленнями (її немає, якщо l2n=2*r3n)
    bottom=[l for l in model.lines if all(abs(pt.x-p.d1n)<TOL for pt in l.points)]
    return {"root": smax({n for l in roots for n in l.nodes}),
            # вище западини різьби (x>d1_n) - уже збіг витка, а не канавка
            "groove": smax({n for l in groove+bottom for n in l.nodes if n.x<p.d1_n}),
            "model": smax(model.nodes),
            "nodes": len(model.nodes)}

def run(p, name='my'):
    "Максимальне екв. напруження ніпеля (западини різьби і зарізьбова канавка), Па"
    r=analyze(p, name)
    return max(r["root"]["seqv"], r["groove"]["seqv"])


if __name__=="__main__":
    import gost13877 as p
    #p.r3n=1.6
    #p.dm=19
    print(analyze(p,'my'))
