#!/usr/bin/env node
// Estado semanal de cartera & comisiones (corte del 8%) por comercial → Slack.
// Lee la cartera (gid=0) y "Sales 90D" del mismo AR consolidado que el dashboard,
// calcula idéntico a la pestaña "Cartera Comisiones", y manda:
//   (A) un DM a cada comercial con su estado del 8%,
//   (B) un resumen general a Elias, Shady y Andrés,
//   (C) un resumen de USA (Juan David + Sebastián + región) a María Ocampo.
// Guardas de calidad: si la data parece rota/vieja, NO envía a nadie; solo alerta a Elias.
//
// Uso:  node tools/cartera-comisiones.mjs [YYYY-MM-DD] [--send|--test|--dry]
//   (sin flag = --dry: imprime, no envía) · --test = manda TODO solo a Elias · --send = producción

import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

const SHEET='19E-_Kj1DjS1q1pTG6MXkvzewRh6oyzIH5cEiyoNCPWg';
const CM_LIMIT=0.08, GREEN=0.05;
const DASH='https://reservasforest.netlify.app';
const gviz = q => `https://docs.google.com/spreadsheets/d/${SHEET}/gviz/tq?tqx=out:csv&${q}&_=${Date.now()}`;

// Slack IDs
const SLACK = {
  'Santiago':'U063AD98QKG','Diego':'U063ADAB06S','Michal':'U063KFZK56Y','Juan David':'U07SU4R60TS',
  'Ricardo':'U08L5AH6950','Isis':'U08USLM7PDM','Samuel':'U06QHULCMTK','Sebastian':'U09UFCANBQX','Luis':'U08L5AGF90A',
  'Maria Isabel':'U0C77PAL5L4' };   // María Isabel Ocampo: tomó USA tras el traspaso de Pablo (comercial completo)
const ELIAS='U063KF99TV2';
const MGMT=[['Elias',ELIAS],['Shady','U063VMM4D89'],['Andres','U063KFZM812']];
const MARIA=['Maria','U0C77PAL5L4'];
const USA_REPS=['Juan David','Sebastian','Maria Isabel'];   // comerciales de USA (resumen a María)

const ALIAS={ 'sebastian':'Sebastian','sebastian carrasquilla':'Sebastian','sebastián':'Sebastian','sebastián carrasquilla':'Sebastian',
  'juan david arango':'Juan David','juan david':'Juan David','santiago carvajal':'Santiago','santiago':'Santiago',
  'samuel janna':'Samuel','samuel':'Samuel','shady bayter':'Shady','shady':'Shady','ricardo matiz':'Ricardo','ricardo':'Ricardo',
  'isis couto':'Isis','isis':'Isis','andres gutierrez':'Andres','andres':'Andres','diego martinez':'Diego','diego m':'Diego','diego':'Diego',
  'luis baquero':'Luis','luis alberto baquero':'Luis','luis':'Luis','luis alberto':'Luis','michal macovic':'Michal','michal':'Michal','pablo':'Pablo',
  'maria isabel':'Maria Isabel','maria isabel ocampo':'Maria Isabel','maria ocampo':'Maria Isabel','maria':'Maria Isabel','maría isabel':'Maria Isabel','maría':'Maria Isabel',
  'new us person':'New US Person','new u.s. person':'New US Person','newus':'New US Person' };
const titleCase=s=>String(s||'').toLowerCase().replace(/\b\w/g,m=>m.toUpperCase());
const norm=c=>{ const s=String(c||'').trim(); if(!s)return 'Unassigned'; return ALIAS[s.toLowerCase()]||titleCase(s); };
// Normalizador de cliente para cruzar cartera ↔ SALES REP ↔ handover (sin acentos, sin paréntesis, sin sufijos).
const normCli=s=>String(s||'').normalize('NFD').replace(/[̀-ͯ]/g,'').toUpperCase().replace(/\([^)]*\)/g,'').replace(/[^A-Z0-9]/g,'').replace(/(LLC|LTD|LIMITED|INC|CORP|CORPORATION|SAS|SRL|GMBH|BV|PTY|PTE|SPZOO|CO)$/,'');
const REGION_REP={'MENA':'Ricardo','DUBAI':'Ricardo','AU':'Samuel','AUSTRALIA':'Samuel'};
// Mapa definitivo del traspaso de Pablo (cliente → dueño final). Fuente de verdad única.
const HOMAP={};
try{ const hm=JSON.parse(readFileSync(new URL('../handover-pablo.json', import.meta.url),'utf8'));
  for(const [cli,own] of Object.entries(hm)){ const k=normCli(cli); if(k) HOMAP[k]=String(own).trim(); }
}catch(e){ console.error('handover-pablo.json no disponible (uso SALES REP col L):', e.message); }
const cleanNum=v=>Number(String(v==null?'':v).replace(/[^0-9.\-]/g,''))||0;
const money=n=>{ const s=n<0?'-':''; return s+'$'+Math.round(Math.abs(n)).toLocaleString('en-US'); };
function parseCSV(t){ const rows=[];let f='',row=[],q=false; for(let i=0;i<t.length;i++){const c=t[i];
  if(q){ if(c==='"'){ if(t[i+1]==='"'){f+='"';i++;} else q=false; } else f+=c; }
  else { if(c==='"')q=true; else if(c===','){row.push(f);f='';} else if(c==='\n'){row.push(f);rows.push(row);row=[];f='';} else if(c!=='\r')f+=c; } }
  if(f.length||row.length){row.push(f);rows.push(row);} return rows; }
const fetchCSV=q=>parseCSV(execFileSync('curl',['-s','--fail','--max-time','60',gviz(q)],{maxBuffer:64*1024*1024,encoding:'utf8'}));
function parseDate(s){ s=String(s||'').trim(); let m;
  if(m=s.match(/^(\d{4})-(\d{2})-(\d{2})/)) return new Date(+m[1],+m[2]-1,+m[3]);
  if(m=s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/)) return new Date(+m[3],+m[1]-1,+m[2]);
  const d=new Date(s); return isNaN(d)?null:d; }
function slackPost(channel,text){
  const out=execFileSync('curl',['-s','--max-time','30','-X','POST','https://slack.com/api/chat.postMessage',
    '-H','Content-Type: application/json; charset=utf-8','-H','Authorization: Bearer proxy-injected',
    '--data',JSON.stringify({channel,text,unfurl_links:false,unfurl_media:false})],{maxBuffer:8*1024*1024,encoding:'utf8'});
  let r; try{r=JSON.parse(out);}catch(e){ throw new Error('Slack no-JSON: '+String(out).slice(0,150)); }
  if(!r.ok) throw new Error('Slack '+channel+': '+(r.error||'?')); return r; }

function diasAlCierre(asOf){ const t=new Date(asOf.getFullYear(),asOf.getMonth(),asOf.getDate());
  let c=new Date(t.getFullYear(),t.getMonth(),5); if(t>c)c=new Date(t.getFullYear(),t.getMonth()+1,5);
  const MES=['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic'];
  return { dias:Math.round((c-t)/86400000), txt:c.getDate()+' '+MES[c.getMonth()] }; }
const dot=pct=>pct>=8?'🔴':pct>=5?'🟡':'🟢';

function main(){
  const argv=process.argv.slice(2);
  const dateArg=argv.find(a=>!a.startsWith('--'));
  const SEND=argv.includes('--send'), TEST=argv.includes('--test'), DRY=!SEND&&!TEST;
  const asOf=dateArg?new Date(dateArg+'T12:00:00'):new Date();
  const MESL=['Enero','Febrero','Marzo','Abril','Mayo','Junio','Julio','Agosto','Septiembre','Octubre','Noviembre','Diciembre'];
  const fechaSemana=`${asOf.getDate()} ${MESL[asOf.getMonth()].toLowerCase()}`;
  const cierre=diasAlCierre(asOf);

  // ── Leer data ──
  let cart, s90, srep, errFatal=null;
  try{ cart=fetchCSV('gid=0'); }catch(e){ errFatal='No pude leer la cartera: '+e.message; }
  try{ s90=fetchCSV('sheet='+encodeURIComponent('Sales 90D')); }catch(e){ errFatal=(errFatal?errFatal+' · ':'')+'No pude leer Sales 90D: '+e.message; }
  try{ srep=fetchCSV('sheet='+encodeURIComponent('SALES REP')); }catch(e){ /* no fatal: si falla, caemos al Sales Rep de QuickBooks */ }

  // ── SALES REP → dueño actual del cliente (misma asignación que el dashboard) ──
  // col "Comercial" (base) + "Hand Over Pablo" + región. Resuelve traspasos de Pablo:
  //  ago-2026+ aplica Hand Over; nov-2026+ el cohorte "New US Person" pasó a María Isabel.
  const REPMAP={};
  if(srep && srep.length){ const H=srep[0].map(h=>String(h||'').trim().toLowerCase());
    const c=(cands)=>{ for(const k of cands){ const i=H.indexOf(k); if(i>=0)return i;} for(let i=0;i<H.length;i++)if(cands.some(k=>H[i].includes(k)))return i; return -1; };
    const iCli=c(['customer','cliente']), iRep=c(['comercial','sales rep','rep']), iReg=c(['region','región']), iHO=c(['hand over']);
    for(let r=1;r<srep.length;r++){ const row=srep[r]||[]; const k=normCli(row[iCli]); if(!k)continue;
      REPMAP[k]={ rep:String(iRep>=0?row[iRep]:'').trim(), ho:String(iHO>=0?row[iHO]:'').trim(), region:String(iReg>=0?row[iReg]:'').trim().toUpperCase() }; }
  }
  const ymNow=asOf.getFullYear()*100+(asOf.getMonth()+1);
  // Bucket de región para desambiguar clientes con el mismo nombre en dos regiones.
  const regBucket=s=>{ s=String(s||'').toUpperCase();
    if(/\bAU\b|AUSTRAL|OCEAN/.test(s)) return 'AU';
    if(/MENA|DUBAI|UAE|MIDDLE/.test(s)) return 'MENA';
    if(/USA|UNITED STATES|AMERICA/.test(s)||s==='US') return 'USA';
    if(/EU|UK|EUROP|BRIT|ENGLAND/.test(s)) return 'EU';
    return s; };
  // Dueño actual del cliente para la cartera/comisiones.
  //  1) región AU/MENA → por la REGIÓN DE LA CARTERA (así Almanac AU no se confunde con Almanac USA).
  //  2) traspaso de Pablo (handover-pablo.json) manda.
  //  3) SALES REP solo si su región concuerda con la de la cartera (evita colisión de nombres).
  //  4) si nada es confiable → Sales Rep de QuickBooks.
  function ownerOf(cliente, rawRep, cartRegion){
    const rb=regBucket(cartRegion);
    if(REGION_REP[rb]) return norm(REGION_REP[rb]);                   // AU→Samuel, MENA→Ricardo (por región de la cartera)
    const key=normCli(cliente);
    const fin=HOMAP[key];                                             // traspaso de Pablo (mapa definitivo)
    if(fin){ if(fin==='Maria Isabel') return norm(ymNow>=202611?'Maria Isabel':'New US Person'); return norm(fin); }
    const e=REPMAP[key];
    const regOK = e && (!rb || !e.region || regBucket(e.region)===rb);   // misma región → SALES REP es confiable
    if(e && regOK){
      if(regBucket(e.region)==='USA'){ let com=(ymNow>=202608&&e.ho)?e.ho:(e.rep||e.ho||'');
        if(ymNow>=202611 && /new\s*u\.?\s*s\.?\s*person/i.test(com)) com='Maria Isabel';
        if(norm(com)!=='Unassigned') return norm(com); }
      else if(norm(e.rep||e.ho)!=='Unassigned') return norm(e.rep||e.ho);
    }
    return norm(rawRep);   // sin match confiable → Sales Rep de QuickBooks
  }

  const problems=[];
  // ── Parse cartera (igual que el dashboard: Balance local>0, excluye intercompany) ──
  const INTERCO=['forestcoffeesl']; const esInterco=c=>INTERCO.includes(String(c||'').toLowerCase().replace(/[^a-z0-9]/g,''));
  const VENC={}; let cartRows=0, totBal=0; const asOfImplied=[];
  if(cart){ const H=cart[0].map(h=>String(h||'').trim().toLowerCase());
    const ci=n=>H.indexOf(n);
    const iRep=ci('sales rep'), iBal=ci('usd balance'), iBalL=ci('balance (local)'), iCus=ci('customer'), iDays=ci('days'), iDue=ci('due date'), iReg=ci('region');
    if(iRep<0||iBal<0||iDays<0){ problems.push('Cartera: faltan columnas (sales rep/usd balance/days).'); }
    else for(let r=1;r<cart.length;r++){ const row=cart[r]||[]; if(!row.length)continue;
      const balL=iBalL>=0?cleanNum(row[iBalL]):cleanNum(row[iBal]); if(!(balL>0))continue;   // saldo pendiente
      if(esInterco(row[iCus])) continue;                                                       // omite intercompany
      const bal=cleanNum(row[iBal]); cartRows++; totBal+=bal;
      const days=Math.round(cleanNum(row[iDays])); const region=String(row[iReg]||'').trim(); const rep=ownerOf(row[iCus], row[iRep], region);
      if(days>0){ const g=VENC[rep]=VENC[rep]||{venc:0,b1:0,b2:0,b3:0,b4:0,regUSA:0};
        g.venc+=bal; if(days<=30)g.b1+=bal; else if(days<=60)g.b2+=bal; else if(days<=90)g.b3+=bal; else g.b4+=bal;
        if(/usa/i.test(region))g.regUSA+=bal;
        const due=parseDate(row[iDue]); if(due) asOfImplied.push(+due+days*86400000); }
    }
  }
  // ── Parse Sales 90D ──
  const VENTAS={}; let nReps=0, totVentas=0;
  if(s90){ const H=s90[0].map(h=>String(h||'').trim().toLowerCase());
    let iRep=H.findIndex(h=>h.includes('rep')||h.includes('comercial')); if(iRep<0)iRep=0;
    let iVen=H.findIndex((h,i)=>i!==iRep && !h.includes('8%')); if(iVen<0)iVen=1;
    for(let r=1;r<s90.length;r++){ const row=s90[r]||[]; let rep=norm(row[iRep]); const v=cleanNum(row[iVen]);
      if(rep==='New US Person') rep='Maria Isabel';   // el cohorte placeholder pasó a María Isabel (alinea ventas con cartera)
      if(rep&&rep!=='Unassigned'&&v>0){ VENTAS[rep]=(VENTAS[rep]||0)+v; nReps++; totVentas+=v; } }
  }

  // ── GUARDAS ──
  if(errFatal) problems.push(errFatal);
  if(cartRows<50) problems.push(`Cartera con solo ${cartRows} filas (esperado ≥50) — ¿no corrió el import?`);
  if(totBal<=0) problems.push('Cartera con saldo total $0.');
  if(nReps<5) problems.push(`Sales 90D con solo ${nReps} comerciales con ventas (esperado ≥5).`);
  if(totVentas<1e6) problems.push(`Ventas 90d totales ${money(totVentas)} (<$1M) — Sales 90D podría estar sin actualizar.`);
  // freshness: mediana de (vencimiento + days) ≈ fecha de refresco del sheet
  if(asOfImplied.length>=10){ const s=asOfImplied.slice().sort((a,b)=>a-b); const med=s[Math.floor(s.length/2)];
    const lag=Math.round((+new Date(asOf.getFullYear(),asOf.getMonth(),asOf.getDate())-med)/86400000);
    if(lag>3) problems.push(`La cartera parece desactualizada ~${lag} días (último refresco ≈ ${new Date(med).toISOString().slice(0,10)}).`);
  }

  if(problems.length){
    const alert=`⚠️ *Cartera & comisiones — NO envié los estados de hoy (${fechaSemana})*\nLa data parece rota o desactualizada, así que no le mandé nada a los comerciales.\n`+
      problems.map(p=>`• ${p}`).join('\n')+`\n\nRevisa el Apps Script / Sales 90D y lo reintentamos.`;
    process.stdout.write('[GUARDA FALLÓ]\n'+alert+'\n');
    if((SEND||TEST)){ try{ slackPost(ELIAS,alert); process.stderr.write('\n[SLACK] alerta enviada a Elias\n'); }catch(e){ process.stderr.write('\n[SLACK] no pude alertar: '+e.message+'\n'); } }
    process.exit(3);
  }

  // ── Filas por comercial (solo los que tienen Slack y ventas) ──
  const rows=Object.keys(SLACK).map(name=>{
    const g=VENC[name]||{venc:0,b1:0,b2:0,b3:0,b4:0}; const ventas=VENTAS[name]||0;
    const pct=ventas>0?g.venc/ventas*100:null;
    const aCobrar=ventas>0?Math.max(0,g.venc-CM_LIMIT*ventas):null;
    const aVerde=ventas>0?Math.max(0,g.venc-GREEN*ventas):null;
    return { name, ventas, venc:g.venc, b1:g.b1,b2:g.b2,b3:g.b3,b4:g.b4, pct, aCobrar, aVerde };
  });
  const MIN_VENTAS=25000;   // bajo esto el % no es confiable (ej. Samuel: Sales 90D no incluye las ventas de AU)
  const sinVentas=rows.filter(r=>r.pct==null).map(r=>r.name);
  const revisar=rows.filter(r=>r.pct!=null && (r.ventas<MIN_VENTAS || r.pct>200)).map(r=>`${r.name} (${r.pct.toFixed(0)}% · ventas90d ${money(r.ventas)})`);
  const ok=rows.filter(r=>r.pct!=null && r.ventas>=MIN_VENTAS && r.pct<=200);

  // ── (A) DM por comercial (Opción A, compacto) ──
  const dmText=r=>{
    const frozen=r.pct>=8?' · se congela al cierre':'';
    const l1=`🧾 *Cartera & comisiones — ${r.name}* · semana del ${fechaSemana}`;
    const l2=`Tu cartera vencida está en *${r.pct.toFixed(1)}%* ${dot(r.pct)} (límite 8%${frozen})`;
    const l3=`Faltan *${cierre.dias===0?'0 (hoy)':cierre.dias} día(s)* para el cierre (${cierre.txt}).`;
    const l4=`💰 Para *no congelar*: ${r.aCobrar>0?`cobra *${money(r.aCobrar)}* esta semana`:'$0 · vas bien 👍'}`;
    const l5=`🟢 Para quedar en verde (<5%): ${r.aVerde>0?`cobra ${money(r.aVerde)}`:'ya estás 🟢'}`;
    const l6=`_Vencida ${money(r.venc)} · Ventas 90d ${money(r.ventas)}_`;
    const l7=`👉 Detalle: ${DASH} · tab Cartera Comisiones`;
    return [l1,l2,l3,l4,l5,l6,l7].join('\n');
  };

  // ── (B) Resumen general ──
  function resumenGeneral(rs){
    const red=rs.filter(r=>r.pct>=8).sort((a,b)=>b.pct-a.pct);
    const yel=rs.filter(r=>r.pct>=5&&r.pct<8).sort((a,b)=>b.pct-a.pct);
    const grn=rs.filter(r=>r.pct<5).sort((a,b)=>a.pct-b.pct);
    const totDestrabar=red.reduce((s,r)=>s+(r.aCobrar||0),0);
    let m=`📊 *Resumen cartera & comisiones — semana del ${fechaSemana}*\nCierre en *${cierre.dias} día(s)* (${cierre.txt}) · límite 8%\n`;
    m+=`\n🔴 *En riesgo de congelar (≥8%):*\n`+(red.length?red.map(r=>`• ${r.name} — ${r.pct.toFixed(1)}% · a cobrar *${money(r.aCobrar)}*`).join('\n'):'• nadie 🎉');
    m+=`\n🟡 *Cerca (5–8%):* `+(yel.length?yel.map(r=>`${r.name} ${r.pct.toFixed(1)}%`).join(' · '):'—');
    m+=`\n🟢 *OK (<5%):* `+(grn.length?grn.map(r=>`${r.name} ${r.pct.toFixed(1)}%`).join(' · '):'—');
    m+=`\n━━━\n*Total a destrabar (los 🔴): ${money(totDestrabar)}*`;
    if(revisar.length) m+=`\n⚠️ _Revisar (ventas 90d incompletas en Sales 90D → % no confiable, no se les mandó DM): ${revisar.join(', ')}_`;
    if(sinVentas.length) m+=`\n_Sin ventas 90d (omitidos): ${sinVentas.join(', ')}_`;
    // Cartera vencida que SALES REP asigna a alguien sin comercial activo (handover vacío, Shady, Pablo…) → visible para corregir
    const SLACKSET=new Set(Object.keys(SLACK));
    const orphan=Object.entries(VENC).filter(([n,g])=>!SLACKSET.has(n)&&g.venc>0).sort((a,b)=>b[1].venc-a[1].venc);
    if(orphan.length) m+=`\n⚠️ _Cartera vencida sin comercial activo (revisar asignación en SALES REP): ${orphan.map(([n,g])=>`${n} ${money(g.venc)}`).join(', ')}_`;
    m+=`\n👉 ${DASH} · tab Comisiones`;
    return m;
  }

  // ── (C) Resumen USA (para María) ──
  function resumenUSA(rs){
    const usa=rs.filter(r=>USA_REPS.includes(r.name));
    const tv=usa.reduce((s,r)=>s+r.ventas,0), tven=usa.reduce((s,r)=>s+r.venc,0);
    const pct=tv>0?tven/tv*100:null, aCob=tv>0?Math.max(0,tven-CM_LIMIT*tv):null;
    let m=`📊 *Cartera USA — semana del ${fechaSemana}*\nRegión USA · cierre en ${cierre.dias} día(s) (${cierre.txt}) · límite 8%\n\n*Por comercial:*\n`;
    m+=usa.map(r=>`• ${r.name} — ${r.pct.toFixed(1)}% ${dot(r.pct)} · vencida ${money(r.venc)} · a cobrar ${r.aCobrar>0?`*${money(r.aCobrar)}*`:'$0'}`).join('\n');
    m+=`\n\n*General USA:* Ventas 90d ${money(tv)} · Vencida ${money(tven)} (${pct==null?'—':`*${pct.toFixed(1)}%* ${dot(pct)}`}) · a cobrar región ${aCob>0?money(aCob):'$0'}`;
    m+=`\n👉 ${DASH}`;
    return m;
  }

  const genMsg=resumenGeneral(ok), usaMsg=resumenUSA(ok);

  // ── Salida ──
  if(DRY){
    process.stdout.write('===== DM EJEMPLO (primer comercial con datos) =====\n'+(ok[0]?dmText(ok[0]):'(sin comerciales)')+'\n\n');
    process.stdout.write('===== RESUMEN GENERAL (Elias/Shady/Andres) =====\n'+genMsg+'\n\n');
    process.stdout.write('===== RESUMEN USA (Maria) =====\n'+usaMsg+'\n');
    process.stdout.write(`\n[DRY] ${ok.length} comerciales con DM · revisar: ${revisar.join('; ')||'—'} · sinVentas: ${sinVentas.join(', ')||'—'}\n`);
    return;
  }

  const results=[];
  if(TEST){
    // Todo solo a Elias, como preview
    const preview=`🧪 *PRUEBA — así le llegaría a cada comercial (ejemplo: ${ok[0]?.name}):*\n\n`+(ok[0]?dmText(ok[0]):'')
      +`\n\n────────\n*▼ Resumen general (a ti, Shady, Andrés):*\n\n`+genMsg
      +`\n\n────────\n*▼ Resumen USA (a María):*\n\n`+usaMsg;
    try{ slackPost(ELIAS,preview); results.push('OK preview→Elias'); }catch(e){ results.push('FALLO preview: '+e.message); }
  } else {
    // PRODUCCIÓN
    ok.forEach(r=>{ const id=SLACK[r.name]; if(!id)return;
      try{ slackPost(id,dmText(r)); results.push('OK '+r.name); }catch(e){ results.push('FALLO '+r.name+': '+e.message); } });
    MGMT.forEach(([n,id])=>{ try{ slackPost(id,genMsg); results.push('OK resumen→'+n); }catch(e){ results.push('FALLO resumen '+n+': '+e.message); } });
    try{ slackPost(MARIA[1],usaMsg); results.push('OK USA→Maria'); }catch(e){ results.push('FALLO USA Maria: '+e.message); }
  }
  process.stderr.write('\n[SLACK] '+results.join(' | ')+'\n');
  if(results.some(r=>r.startsWith('FALLO'))) process.exit(2);
}
main();
