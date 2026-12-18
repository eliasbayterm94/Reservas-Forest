/**
 * ROTACIÓN CON INVENTARIO PROMEDIO DIARIO — proyecto Control de Inventario
 * ---------------------------------------------------------------
 * Va como archivo aparte en el mismo proyecto que dashboard-principal-completo.gs.
 * buildDataFromRaw lo llama y publica el resultado como `rotacion_prom`.
 *
 * Por qué (Laura, 2026-12-05/07): la rotación anterior dividía las ventas del
 * periodo entre el inventario de HOY. Los lotes que llegaron y se vendieron
 * dentro del periodo sumaban arriba pero no abajo, y la venta facturada antes
 * de que el café llegara (en tránsito) también contaba. UK salía con 26 días
 * de inventario y 447 de vejez.
 *
 * Reglas aprobadas el 5-dic:
 *   1. Venta en tránsito (facturada antes de la llegada del lote) fuera, y
 *      descontada de la llegada: ese café nunca fue inventario en bodega.
 *   2. Direct From Colombia fuera (no pasa por bodega).
 *   3. El inventario incluye lo reservado (misma base que la vejez).
 *   4. Llegada = SIEMPRE la ETA, pero solo si el lote ya está On Spot. Un lote
 *      On Float hoy no ha llegado, aunque su ETA ya haya pasado.
 *   5. Periodo de comisiones = 90 días: los 3 últimos meses cerrados (Laura,
 *      7-dic; antes se habló de trimestre calendario). También mes cerrado y 12 meses.
 *   6. Detalle por lote auditable: cada lote trae su inventario promedio, su
 *      venta y su llegada, y el tablero lo descarga en Excel.
 *
 * Cómo se reconstruye el inventario de cada día, hacia atrás desde hoy:
 *   inventario(lote, día t) = kg del lote hoy + kg vendidos de él DESPUÉS de t
 *   (solo ventas desde su llegada), y 0 antes de que llegue.
 * Inventario promedio = Σ inventario diario ÷ días del periodo.
 * Días de inventario = días del periodo × inventario promedio ÷ kg vendidos.
 * Rotación (x/año)   = 365 ÷ días de inventario.
 *
 * Pendiente: congelar el cierre de cada periodo. Hoy los meses cerrados se
 * recalculan con cada actualización del caché.
 */

const RP_DIA_MS = 86400000;

function rpMedianoche_(d){ return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }
function rpIso_(d){ return Utilities.formatDate(d, Session.getScriptTimeZone(), 'yyyy-MM-dd'); }

// Periodos (Laura, 2026-12-07: para comisiones son 90 días, no trimestre):
// los 3 últimos meses cerrados, el último mes cerrado y 12 meses móviles. Las
// claves son las mismas del cálculo anterior (90d, 30d, 12m).
// 'mes' = mes en curso, del día 1 a hoy (Laura, 2026-12-18: ver cómo va el mes
// antes de que cierre). Es parcial: sus días son los transcurridos.
function rpPeriodos_(hoy){
  const fin   = new Date(hoy.getFullYear(), hoy.getMonth(), 0);        // último día del mes pasado
  const ini90 = new Date(hoy.getFullYear(), hoy.getMonth()-3, 1);
  const ini30 = new Date(hoy.getFullYear(), hoy.getMonth()-1, 1);
  const iniMes = new Date(hoy.getFullYear(), hoy.getMonth(), 1);
  const ini12 = new Date(hoy.getTime() - 364*RP_DIA_MS);
  const MES = ['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic'];
  return [
    {key:'90d', label: '90 días ('+MES[ini90.getMonth()]+'–'+MES[fin.getMonth()]+' cerrados)', desde: rpMedianoche_(ini90), hasta: rpMedianoche_(fin)},
    {key:'30d', label: 'Mensual ('+MES[ini30.getMonth()]+' cerrado)', desde: rpMedianoche_(ini30), hasta: rpMedianoche_(fin)},
    {key:'mes', label: 'Mes en curso ('+MES[hoy.getMonth()]+', 1–'+hoy.getDate()+')', desde: rpMedianoche_(iniMes), hasta: hoy},
    {key:'12m', label: '12 meses móviles', desde: rpMedianoche_(ini12), hasta: hoy},
  ];
}

/**
 * inv: los lotes de CONSOLIDADO tal como los arma buildDataFromRaw (On Spot y On Float).
 * ventasRows: filas crudas de "Informe Inventario 22+".
 * warehouseToRegion: el mapa bodega → región de buildDataFromRaw.
 */
function buildRotacionPromedio_(inv, ventasRows, warehouseToRegion, hoyDate){
  const hoy = rpMedianoche_(hoyDate);
  const periodos = rpPeriodos_(hoy);
  const W0 = periodos.reduce((m,p)=> p.desde<m ? p.desde : m, hoy);
  const idx = d => Math.round((rpMedianoche_(d) - W0)/RP_DIA_MS);
  const hoyIdx = idx(hoy);
  const perIdx = periodos.map(p=>({a: idx(p.desde), b: idx(p.hasta), dias: idx(p.hasta)-idx(p.desde)+1}));
  const DFC = 'Direct From Colombia';

  const excl = {};
  periodos.forEach(p=> excl[p.key] = {transito_kg:0, dfc_kg:0, sin_bodega_kg:0, sin_ico_kg:0});
  const enPeriodos = (i, fn) => perIdx.forEach((p,k)=>{ if(i>=p.a && i<=p.b) fn(periodos[k].key, k); });

  if(!ventasRows.length || !('ICO' in ventasRows[0])){
    return {error:'La hoja "Informe Inventario 22+" no tiene la columna ICO: no se puede calcular el inventario promedio por lote.',
            periodos: periodos.map(p=>({key:p.key,label:p.label,desde:rpIso_(p.desde),hasta:rpIso_(p.hasta),dias:Math.round((p.hasta-p.desde)/RP_DIA_MS)+1})),
            lotes: [], excluidas: excl};
  }

  // ---- Lotes de hoy (CONSOLIDADO) ----
  const lotes = {};   // ico → lote
  inv.forEach(r=>{
    if(!r.ico || r.series==='SERVICE') return;
    if(lotes[r.ico] && lotes[r.ico].status==='On Spot') return;   // si un ICO aparece dos veces, manda el físico
    let llegada = null;
    if(r.status==='On Spot' && r.vejez_dias>0 && r.vejez_dias<3650) llegada = new Date(hoy.getTime() - Math.round(r.vejez_dias)*RP_DIA_MS);
    lotes[r.ico] = {ico:r.ico, status:r.status, region:r.region, warehouse:r.warehouse, category:r.series,
      product:r.product, stock: r.status==='On Spot' ? (r.total_kg||0) : 0, llegada, llegada_fuente: llegada?'ETA (CONSOLIDADO)':'', ventas:[]};
  });

  // ---- Ventas ----
  ventasRows.forEach(row=>{
    const category = toStr(row['Category']);
    if(!category || category==='NOT FOUND' || category==='SERVICE') return;
    const dt = parseGSheetDate(row['Transaction Date']);
    if(!dt) return;
    const i = idx(dt);
    if(i<0 || i>hoyIdx) return;
    const kg = toNum(row['Quantity (Line > Sales Item Line Detail)']) * toNum(row['SIZE']);
    if(!kg) return;
    const ico = toStr(row['ICO']);
    const whVenta = toStr(row['Warehouse**']);
    if(whVenta===DFC){ enPeriodos(i, k=> excl[k].dfc_kg += kg); return; }
    if(!ico){ enPeriodos(i, k=> excl[k].sin_ico_kg += kg); return; }
    let L = lotes[ico];
    if(!L){
      if(!whVenta || !warehouseToRegion[whVenta]){ enPeriodos(i, k=> excl[k].sin_bodega_kg += kg); return; }
      L = lotes[ico] = {ico, status:'Agotado', region: warehouseToRegion[whVenta], warehouse: whVenta, category,
        product: toStr(row['Name']), stock:0, llegada:null, llegada_fuente:'', ventas:[]};
    }
    if(L.warehouse===DFC){ enPeriodos(i, k=> excl[k].dfc_kg += kg); return; }
    const eta = parseGSheetDate(row['ETA']);
    if(!L.llegada && eta && L.status!=='On Float'){ L.llegada = rpMedianoche_(eta); L.llegada_fuente = 'ETA (ventas)'; }
    L.ventas.push({i, kg});
  });

  // ---- Inventario diario hacia atrás, por lote ----
  const salida = [];
  Object.keys(lotes).forEach(ico=>{
    const L = lotes[ico];
    if(L.warehouse===DFC) return;
    if(!L.llegada && L.status!=='On Float' && L.ventas.length){
      // Sin ETA en ningún lado: la primera venta es lo más tarde que pudo llegar.
      L.llegada = new Date(W0.getTime() + Math.min.apply(null, L.ventas.map(v=>v.i))*RP_DIA_MS);
      L.llegada_fuente = 'estimada (1a venta)';
    }
    if(!L.llegada && L.status==='On Spot'){
      // En bodega pero sin ETA (Vejes vacío) y sin ventas: se asume que estuvo todo el periodo.
      L.llegada = W0; L.llegada_fuente = 'sin ETA (todo el periodo)';
    }
    const llegIdx = L.llegada ? idx(L.llegada) : Infinity;   // On Float: nunca llegó
    const ventaDia = {};
    const p = periodos.map(()=>({kgdias:0, edad:0, venta:0, transito:0}));
    L.ventas.forEach(v=>{
      const enBodega = v.i >= llegIdx;
      if(enBodega) ventaDia[v.i] = (ventaDia[v.i]||0) + v.kg;
      perIdx.forEach((q,k)=>{ if(v.i>=q.a && v.i<=q.b){ if(enBodega) p[k].venta += v.kg; else p[k].transito += v.kg; } });
    });
    if(llegIdx!==Infinity){
      let resto = L.stock;
      for(let t=hoyIdx; t>=0 && t>=llegIdx; t--){
        const invT = resto>0 ? resto : 0;    // inventario al cierre del día t
        if(invT){
          for(let k=0;k<perIdx.length;k++){
            const q = perIdx[k];
            if(t>=q.a && t<=q.b){ p[k].kgdias += invT; p[k].edad += invT*(t-llegIdx); }
          }
        }
        resto += ventaDia[t]||0;
      }
    }
    if(!p.some(x=> x.kgdias || x.venta || x.transito)) return;
    periodos.forEach((per,k)=>{ excl[per.key].transito_kg += p[k].transito; });
    const r1 = v => Math.round(v*10)/10;
    const fila = {ico:L.ico, status:L.status, region:L.region, warehouse:L.warehouse, category:L.category, product:L.product,
      llegada: L.llegada ? rpIso_(L.llegada) : null, llegada_fuente: L.llegada_fuente, stock_hoy: r1(L.stock), p:{}};
    // p[key] = [inventario promedio kg, kg vendidos desde bodega, kg vendidos en tránsito, vejez promedio en el periodo]
    periodos.forEach((per,k)=>{
      const x = p[k], d = perIdx[k].dias;
      if(x.kgdias || x.venta || x.transito) fila.p[per.key] = [r1(x.kgdias/d), r1(x.venta), r1(x.transito), x.kgdias ? r1(x.edad/x.kgdias) : null];
    });
    salida.push(fila);
  });

  Object.keys(excl).forEach(k=> Object.keys(excl[k]).forEach(c=> excl[k][c] = Math.round(excl[k][c])));
  return {
    periodos: periodos.map((p,k)=>({key:p.key, label:p.label, desde:rpIso_(p.desde), hasta:rpIso_(p.hasta), dias:perIdx[k].dias})),
    lotes: salida,
    excluidas: excl,
  };
}
