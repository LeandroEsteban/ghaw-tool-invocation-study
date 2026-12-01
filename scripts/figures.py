"""Publication figures. Produce single-page vector PDF, SVG and 300 dpi PNG."""
from collections import Counter
import textwrap
import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import FancyBboxPatch
from matplotlib.ticker import PercentFormatter
import numpy as np

from common import CATEGORIES, enabled, read_csv

BLUE = "#235d83"
ORANGE = "#a94c2c"
TEAL = "#288071"
INK = "#1b2732"
GRAY = "#85909a"
LIGHT = "#f0f3f5"
CAT = ["Recuperación", "Ejecución", "Modificación", "Control", "Sin clasificar"]
SEQMAP = LinearSegmentedColormap.from_list("evidence_blue", ["#eff4f7", "#a5c6d9", "#235d83", "#143751"])
SEQMAP.set_bad("#ececec")
FAIL_LABEL = {"post":"Posterior", "pre":"Previo", "unknown":"Indeterminado"}
CAUSE = {"authentication":"Autenticación","rate_limit":"Límite de tasa","quota":"Cuota",
         "downstream_step":"Paso posterior","safe_outputs_postprocess":"Posprocesado de salidas","unknown":"Indeterminada"}

def style():
    plt.rcParams.update({"font.family":"DejaVu Sans","font.size":9,"axes.labelsize":9,"axes.titlesize":10,
                         "axes.titleweight":"medium","text.color":INK,"axes.labelcolor":INK,
                         "xtick.color":INK,"ytick.color":INK,"axes.spines.top":False,"axes.spines.right":False,
                         "axes.axisbelow":True,"figure.facecolor":"white","axes.facecolor":"white",
                         "svg.fonttype":"path","svg.hashsalt":"ghaw-final-25","pdf.fonttype":42})

def save(fig, out, name):
    for ext, meta in (("png",{"Software":"GHAW results package"}),
                      ("pdf",{"Creator":"GHAW results package","CreationDate":None,"ModDate":None}),
                      ("svg",{"Creator":"GHAW results package","Date":None})):
        folder = out / "figures" / ext
        folder.mkdir(parents=True, exist_ok=True)
        fig.savefig(folder / f"{name}.{ext}",dpi=300,facecolor="white",metadata=meta)
    plt.close(fig)

def grid(ax):
    ax.grid(axis="x",color="#dfe5ea",linewidth=.6)
    ax.tick_params(axis="y",length=0)

def heat(ax, a, labels, title, upper, kind="pct"):
    boundaries=np.arange(len(labels)+1)-.5
    image=ax.pcolormesh(boundaries,boundaries,np.ma.masked_invalid(a),cmap=SEQMAP,vmin=0,vmax=upper,
                        shading="flat",antialiased=False)
    ax.set_aspect("equal")
    ax.set_ylim(len(labels)-.5,-.5)
    ax.set_xticks(range(len(labels)),labels,rotation=35,ha="right",fontsize=8)
    ax.set_yticks(range(len(labels)),labels,fontsize=8)
    ax.set(xlabel="Destino",ylabel="Origen",title=title)
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    for (i,j),value in np.ndenumerate(a):
        if np.isnan(value):
            token="·"
        elif kind=="pct":
            token="<1%" if 0 < value < .01 else f"{value:.0%}"
        else:
            token=str(int(value))
        ax.text(j,i,token,ha="center",va="center",fontsize=8 if len(labels)<6 else 7,
                color="white" if value>upper*.61 else INK)
    return image

def get_matrix(out, file, rows, col):
    values = {(x["from"],x["to"]): x[col] for x in read_csv(out/"results"/file)}
    return np.array([[float(values[a,b]) if values[a,b] else np.nan for b in rows] for a in rows])

def flow(out,s):
    g,r,q = (s[k] for k in ("general","rq1","rq2"))
    f,ax=plt.subplots(figsize=(7.1,3.18),layout="constrained")
    ax.set(xlim=(0,10),ylim=(0,7))
    ax.axis("off")
    def box(x,y,w,h,txt,filled=False):
        ax.add_patch(FancyBboxPatch((x,y),w,h,boxstyle="round,pad=0.10,rounding_size=0.11",
            facecolor=BLUE if filled else LIGHT,edgecolor=BLUE,linewidth=.8))
        ax.text(x+w/2,y+h/2,txt,ha="center",va="center",color="white" if filled else INK)
    def arrow(a,b):
        ax.annotate("",xy=b,xytext=a,arrowprops={"arrowstyle":"->","color":GRAY,"linewidth":1.05})
    box(.25,4.90,2.7,1.14,f"{g['listed']:,} runs enumerados\n25 repositorios".replace(","," "))
    box(3.65,4.90,2.7,1.14,f"{g['acquired']} intentos\nde adquisición")
    box(7.04,4.90,2.7,1.14,f"{g['saved']} ZIP\nde agente")
    arrow((3.08,5.46),(3.56,5.46));arrow((6.47,5.46),(6.94,5.46))
    ax.text(5,4.05,f"{g['listed']-g['acquired']:,} sin adquisición · {g['acquired']-g['saved']} intentos sin ZIP".replace(","," "),
            ha="center",va="center",fontsize=8,color=INK)
    branch_y=3.51
    ax.plot([8.4,8.4,5],[4.80,branch_y,branch_y],color=GRAY,lw=.95)
    ax.plot([2.63,7.37],[branch_y,branch_y],color=GRAY,lw=.95)
    box(.80,1.78,3.65,1.08,f"RQ1 · {r['runs']} runs de conteo\n{r['sequence_runs']} con secuencias verificables",True)
    box(5.55,1.78,3.65,1.08,f"RQ2 · {q['success']} éxitos y {q['failure']} fallos\n{q['strata']} estratos comparables",True)
    arrow((2.63,branch_y),(2.63,2.98));arrow((7.37,branch_y),(7.37,2.98))
    ax.text(5,.68,"Las cohortes RQ1 y RQ2 se superponen parcialmente.",ha="center",fontsize=8)
    save(f,out,"fig01_seleccion")

def coverage(out):
    rows=sorted(read_csv(out/"results/general/repository_coverage.csv"),
                key=lambda r:(-int(r["acquisition_attempted"]),r["repository"]))
    f,ax=plt.subplots(figsize=(7.1,6.35),layout="constrained")
    offsets=np.zeros(len(rows))
    for col,label,color in (("technical_success","Éxito",BLUE),("technical_failure","Fallo",ORANGE),
                            ("other_conclusions","Otra conclusión",GRAY)):
        v=np.array([int(r[col]) for r in rows])
        ax.barh(range(len(rows)),v,left=offsets,color=color,label=label,height=.67)
        offsets+=v
    ax.scatter([int(r["rq1_runs"]) for r in rows],range(len(rows)),s=19,marker="D",zorder=3,
               facecolor="white",edgecolor=INK,label="Conteo RQ1")
    labels=[r["repository"].replace("copilot-user-level-statistics-viewer","copilot-user-level-\nstatistics-viewer")
            for r in rows]
    ax.set_yticks(range(len(rows)),labels,fontsize=7.4)
    ax.invert_yaxis();ax.set_xlabel("Ejecuciones");grid(ax)
    ax.legend(loc="lower right",frameon=True,facecolor="white",fontsize=8)
    save(f,out,"fig02_cobertura_repositorios")

def conclusions(out, s):
    counts=s["general"]["conclusions"]
    labels={"success":"Éxito","failure":"Fallo","skipped":"Omitido","cancelled":"Cancelado","action_required":"Requiere acción"}
    v=sorted(counts,key=lambda k:-counts[k])
    f,ax=plt.subplots(figsize=(3.75,2.7),layout="constrained")
    bar=ax.barh([labels.get(i,i) for i in v],[counts[i] for i in v],
                color=[BLUE if i=="success" else ORANGE if i=="failure" else GRAY for i in v],height=.62)
    ax.bar_label(bar,padding=3,fontsize=8)
    ax.set_xlim(0,max(counts.values())*1.16)
    ax.set_xlabel("Intentos de adquisición");ax.invert_yaxis();grid(ax)
    save(f,out,"fig03_conclusiones")

def frequencies(out,s):
    rows=s["rq1"]["top_tools"]
    f,ax=plt.subplots(figsize=(4.2,3.63),layout="constrained")
    bar=ax.barh([x["tool_name"] for x in rows],[x["count"] for x in rows],
                color=[GRAY if x["tool_name"] == x["level"] else BLUE for x in rows],height=.65)
    ax.bar_label(bar,padding=3,fontsize=8)
    ax.set_xlim(0,rows[0]["count"]*1.19);ax.set_xlabel("Invocaciones");ax.invert_yaxis();grid(ax)
    save(f,out,"fig04_herramientas_rq1")
    categories=s["rq1"]["categories"]
    f,ax=plt.subplots(figsize=(5.0,3.0),layout="constrained")
    pos=np.arange(len(CAT))
    for i,(col,label,color) in enumerate((("share_pooled","Por invocación",BLUE),("share_equal_run","Por run",TEAL),
                           ("share_equal_repository","Por repositorio",ORANGE))):
        ax.barh(pos+(i-1)*.21,[r[col] for r in categories],height=.19,label=label,color=color)
    ax.set_yticks(pos,CAT);ax.invert_yaxis();ax.set(xlabel="Proporción",xlim=(0,.70))
    ax.xaxis.set_major_formatter(PercentFormatter(1))
    ax.legend(loc="upper center",bbox_to_anchor=(.53,1.18),ncol=3,frameon=False,fontsize=7.8)
    grid(ax);save(f,out,"fig05_composicion_rq1")

def boxes(out,c):
    seqs=(c.rq1,[r for r in c.rq2 if r["conclusion"]=="success"],[r for r in c.rq2 if r["conclusion"]=="failure"])
    f,axs=plt.subplots(1,2,figsize=(7.1,2.85),layout="constrained")
    for ax,key,title in zip(axs,("invocations","distinct_tools"),("Invocaciones por run","Herramientas distintas por run")):
        values=[[c.metrics[r["run_key"]][key] for r in seq] for seq in seqs]
        labels=[f"{x}\n(n={len(v)})" for x,v in zip(("RQ1","RQ2 éxito","RQ2 fallo"),values)]
        b=ax.boxplot(values,tick_labels=labels,showfliers=True,patch_artist=True,medianprops={"color":"white","linewidth":1.5},
             flierprops={"marker":".","markersize":3,"markeredgecolor":GRAY})
        for patch,color in zip(b["boxes"],(TEAL,BLUE,ORANGE)):
            patch.set_facecolor(color);patch.set_edgecolor(color)
        ax.set_ylabel(title);ax.grid(axis="y",color="#dfe5ea",linewidth=.6)
        if key=="invocations":
            ax.set_yscale("log")
    save(f,out,"fig06_distribuciones_por_run")

def heatmaps(out,s,c):
    r = s["rq1"]
    f,axs=plt.subplots(1,2,figsize=(7.1,3.05),layout="constrained")
    counts=get_matrix(out,"rq1/transitions/category_long.csv", CATEGORIES,"count")
    prob=get_matrix(out,"rq1/transitions/category_long.csv", CATEGORIES,"p_to_given_from")
    heat(axs[0],counts,CAT,f"Frecuencia (n={r['pairs']} pares)",np.max(counts),"count")
    heat(axs[1],prob,CAT,"Probabilidad por fila",1)
    save(f,out,"fig07_transiciones_categorias_rq1")

    rows=read_csv(out/"results/rq1/transitions/tool_long.csv")
    weights=Counter()
    for row in rows:
        weights[row["from"]]+=int(row["count"])
        weights[row["to"]]+=int(row["count"])
    axes=sorted(weights,key=lambda v:(-weights[v],v))[:7]
    v=get_matrix(out,"rq1/transitions/tool_long.csv",axes,"p_to_given_from")
    f,ax=plt.subplots(figsize=(5.4,4.45),layout="constrained")
    heat(ax,v,[c.tool_name(x) for x in axes],"Siete herramientas con mayor participación en pares",1)
    f.supxlabel("Denominadores con todos los destinos",fontsize=8,color=INK)
    save(f,out,"fig08_transiciones_herramientas_rq1")

    q=s["rq2"]
    f,axs=plt.subplots(1,2,figsize=(7.1,3.1),layout="constrained")
    for ax,status,text,n in zip(axs,("success","failure"),("Éxito","Fallo"),(q["pairs_success"],q["pairs_failure"])):
        prob=get_matrix(out,f"rq2/transitions/{status}/category_long.csv",CATEGORIES,"p_to_given_from")
        heat(ax,prob,CAT,f"{text} (n={n} pares)",1)
    f.supxlabel(f"{q['sequence_strata']} estratos · Probabilidad por fila · Gris indica origen sin observar",fontsize=8)
    save(f,out,"fig09_transiciones_rq2")

def failures(out):
    rows=read_csv(out/"results/rq2/failure_analysis/by_stage_and_type.csv")
    by_cause=Counter()
    for r in rows:
        by_cause[r["cause_combination"]]+=int(r["runs"])
    names=sorted(by_cause,key=lambda item:(-by_cause[item],item))
    lookup={(r["stage"],r["cause_combination"]):int(r["runs"]) for r in rows}
    f,ax=plt.subplots(figsize=(5.6,3.28),layout="constrained")
    positions=np.arange(len(names))
    bottom=np.zeros(len(names))
    for key,color in (("pre",BLUE),("post",ORANGE),("unknown",GRAY)):
        v=np.array([lookup.get((key,label),0) for label in names])
        ax.barh(positions,v,left=bottom,height=.70,color=color,label=FAIL_LABEL[key])
        bottom+=v
    ax.set_yticks(positions,[textwrap.fill(" + ".join(CAUSE.get(s,s) for s in label.split("|")),24)
                             for label in names]);ax.invert_yaxis()
    for i,n in enumerate(bottom):
        ax.text(n+1,i,str(int(n)),va="center",fontsize=8)
    ax.set(xlabel="Runs con conclusión técnica failure",xlim=(0,max(bottom)*1.15))
    ax.legend(loc="lower right",frameon=False,fontsize=8)
    grid(ax)
    save(f,out,"fig10_etapas_fallo")

def strata_delta(out,c):
    data=[r for r in read_csv(out/"results/rq2/comparisons/within_stratum_differences.csv") if r["metric"]=="invocations"]
    data.sort(key=lambda d:float(d["delta_failure_minus_success"]))
    repeated=Counter(r["workflow_key"] for r in data)
    workflows = {r["workflow_key"]:r["workflow_path"].rsplit("/",1)[-1].removesuffix(".lock.yml") for r in c.workflows}
    names=[("copilot-stats" if r["repository"].startswith("asizikov-demos/") else r["repository"].split("/")[-1])
           + " / " + workflows[r["workflow_key"]]
           + (f" · {r['rq2_stratum'][:4]}" if repeated[r["workflow_key"]]>1 else "") for r in data]
    f,ax=plt.subplots(figsize=(5.9,3.65),layout="constrained")
    x=[float(r["delta_failure_minus_success"]) for r in data]
    ax.barh(range(len(x)),x,color=[ORANGE if n>0 else BLUE for n in x],height=.62)
    ax.axvline(0,color=INK,lw=.75)
    ax.set_yticks(range(len(x)),names,fontsize=8);ax.set_xlabel("Diferencia de medianas (fallo menos éxito)")
    ax.set_xlim(min(x)-5,max(x)+5);grid(ax)
    save(f,out,"fig11_diferencias_rq2")

def render(out,corpus,summary):
    style()
    flow(out,summary)
    coverage(out)
    conclusions(out,summary)
    frequencies(out,summary)
    boxes(out,corpus)
    heatmaps(out,summary,corpus)
    failures(out)
    strata_delta(out,corpus)

