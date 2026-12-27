const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/js/pincode_lookup.js'), 'utf8');
function element(value='') {
  return {value, disabled:false, style:{}, dataset:{}, textContent:'', children:[], listeners:{},
    get options(){return this.children;},
    appendChild(child){this.children.push(child);},
    replaceChildren(){this.children=[];this.value='';},
    addEventListener(event,fn){(this.listeners[event] ||= []).push(fn);},
    emit(event){for(const fn of this.listeners[event] || [])fn.call(this);}};
}
const office = (name, changes={}) => ({name,locality:name,city:'Bangalore',state:'Karnataka',branch_type:'Sub Post Office',...changes});
function setup(values={}) {
  const ids=['pincode_field','post_office_field','pincode_spinner','pincode_status','locality_field','city_field','state_field'];
  const fields=Object.fromEntries(ids.map(id=>[id,element(values[id] || '')]));
  fields.pincode_field.dataset.lookupUrl='/billing/api/pincode-lookup';
  fields.state_field.children=['','Karnataka','Tamil Nadu'].map(value=>({value}));
  const pending=[];const timers=new Map();let next=0;
  vm.runInNewContext(source,{
    document:{getElementById(id){return fields[id];},createElement(){return element();}},
    AbortController,
    fetch(url,options){return new Promise((resolve,reject)=>pending.push({url,options,resolve,reject}));},
    setTimeout(fn){const id=++next;timers.set(id,fn);return id;},clearTimeout(id){timers.delete(id);}
  });
  return {fields,pending,
    type(value){fields.pincode_field.value=value;fields.pincode_field.emit('input');},
    wait(){const all=[...timers.values()];timers.clear();all.forEach(fn=>fn());},
    async answer(index,offices){pending[index].resolve({ok:true,json:async()=>({success:true,post_offices:offices})});await new Promise(setImmediate);},
    select(index){fields.post_office_field.value=String(index);fields.post_office_field.emit('change');}
  };
}

test('debounces six-digit PIN input and populates a safe post-office dropdown',async()=>{
  const p=setup();p.type('56x0001');p.wait();
  assert.equal(p.pending[0].url,'/billing/api/pincode-lookup?pincode=560001');
  await p.answer(0,[office('Bangalore G.P.O.'),office('<Museum Road>')]);
  assert.equal(p.fields.post_office_field.disabled,false);
  assert.equal(p.fields.post_office_field.options[2].textContent,'<Museum Road> — Sub Post Office — Bangalore');
  assert.equal(p.fields.locality_field.value,'');
  assert.equal(p.fields.city_field.value,'Bangalore');
  assert.equal(p.fields.state_field.value,'Karnataka');
  p.select(1);assert.equal(p.fields.locality_field.value,'<Museum Road>');
  assert.equal(p.fields.pincode_spinner.style.display,'none');
});

test('single post office fills all three address fields automatically',async()=>{
  const p=setup();p.type('560001');p.wait();await p.answer(0,[office('Museum Road')]);
  assert.equal(p.fields.post_office_field.value,'0');
  assert.equal(p.fields.locality_field.value,'Museum Road');
  assert.equal(p.fields.city_field.value,'Bangalore');assert.equal(p.fields.state_field.value,'Karnataka');
});

test('an edit-page lookup preserves saved address values and matches a saved post office',async()=>{
  const p=setup({pincode_field:'560001',locality_field:'Museum Road',city_field:'Bangalore',state_field:'Karnataka'});
  await p.answer(0,[office('Bangalore G.P.O.'),office('Museum Road')]);
  assert.equal(p.fields.post_office_field.value,'1');
  assert.equal(p.fields.locality_field.value,'Museum Road');
  p.type('560002');assert.equal(p.fields.locality_field.value,'Museum Road','Saved address is not automatically owned/cleared');
});

test('initial lookup never replaces a custom saved locality or city',async()=>{
  const p=setup({pincode_field:'560001',locality_field:'My neighbourhood',city_field:'My town',state_field:'Karnataka'});
  await p.answer(0,[office('Museum Road')]);
  assert.equal(p.fields.locality_field.value,'My neighbourhood');assert.equal(p.fields.city_field.value,'My town');
  p.select(0);assert.equal(p.fields.locality_field.value,'Museum Road','Explicit selection fills the address');
});

test('changing PIN clears old automatic values but preserves manual corrections',async()=>{
  const p=setup();p.type('560001');p.wait();await p.answer(0,[office('Museum Road')]);
  p.fields.locality_field.value='My correction';p.fields.locality_field.emit('input');
  p.type('560002');assert.equal(p.fields.locality_field.value,'My correction');
  assert.equal(p.fields.city_field.value,'');assert.equal(p.fields.state_field.value,'');
  p.wait();await p.answer(1,[office('New office',{city:'Other district',state:'Tamil Nadu'})]);
  assert.equal(p.fields.city_field.value,'Other district');assert.equal(p.fields.state_field.value,'Tamil Nadu');
});

test('late responses never overwrite a newer PIN result',async()=>{
  const p=setup();p.type('560001');p.wait();p.type('560002');p.wait();
  assert.equal(p.pending[0].options.signal.aborted,true);
  await p.answer(1,[office('New office')]);await p.answer(0,[office('Old office')]);
  assert.equal(p.fields.locality_field.value,'New office');
});

test('clearing an in-flight PIN prevents stale results and hides the spinner',async()=>{
  const p=setup();p.type('560001');p.wait();p.type('');await p.answer(0,[office('Old office')]);
  assert.equal(p.fields.post_office_field.disabled,true);assert.equal(p.fields.locality_field.value,'');
  assert.equal(p.fields.pincode_spinner.style.display,'none');
});

test('manual edits while a response is pending are preserved',async()=>{
  const p=setup();p.type('560001');p.wait();p.fields.city_field.value='Typed town';
  p.fields.city_field.emit('input');await p.answer(0,[office('Museum Road')]);
  assert.equal(p.fields.city_field.value,'Typed town');
});

test('API failures keep manual address entry available',async()=>{
  const p=setup({locality_field:'Manual locality',city_field:'Manual city',state_field:'Karnataka'});
  p.type('560001');p.wait();p.pending[0].resolve({ok:true,json:async()=>({success:false,error:'PIN lookup unavailable — fill manually'})});
  await new Promise(setImmediate);
  assert.equal(p.fields.post_office_field.disabled,true);
  assert.equal(p.fields.locality_field.value,'Manual locality');assert.equal(p.fields.city_field.value,'Manual city');
  assert.match(p.fields.pincode_status.textContent,/fill manually/);
});

test('PINs starting with zero never trigger network requests',()=>{
  const p=setup();p.type('000001');p.wait();assert.equal(p.pending.length,0);
});

test('a normalized provider state absent from the static options can still be selected',async()=>{
  const p=setup();p.type('110001');p.wait();await p.answer(0,[office('Test office',{state:'Delhi'})]);
  assert.equal(p.fields.state_field.value,'Delhi');
  assert.ok(p.fields.state_field.options.some(o=>o.value==='Delhi'));
});
