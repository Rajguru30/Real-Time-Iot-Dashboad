// Join channel room for realtime
const socket = io();
socket.emit("join_channel", { channel_id: window.CHANNEL_ID });

// Simple chart factory
function createChart(ctx, label, color) {
  return new Chart(ctx, {
    type: "line",
    data: { labels: [], datasets: [{ label, data: [], borderColor: color, backgroundColor: color+"22", tension: 0.3, fill: true, pointRadius: 2 }] },
    options: {
      responsive: true,
      scales: { x: { title: { display: true, text: "Time" } }, y: { beginAtZero: false } },
      plugins: { legend: { display: true } }
    }
  });
}

// Chart refs
const tChart = createChart(document.getElementById("temperatureChart"), "Temperature (°C)", "red");
const hChart = createChart(document.getElementById("humidityChart"), "Humidity (%)", "blue");
const vChart = createChart(document.getElementById("voltageChart"), "Voltage (V)", "green");
const cChart = createChart(document.getElementById("currentChart"), "Current (A)", "orange");

// Update helpers
function pushPoint(chart, ts, val, max=40){
  chart.data.labels.push(ts);
  chart.data.datasets[0].data.push(val);
  if(chart.data.labels.length > max){ chart.data.labels.shift(); chart.data.datasets[0].data.shift(); }
  chart.update();
}
function setLive(id, v){ const el = document.getElementById(id); if(el) el.textContent = v; }

// Load recent history
(async function loadHistory(){
  const url = `/api/channels/${window.CHANNEL_ID}/feeds.json?api_key=${window.READ_KEY}&results=40`;
  const res = await fetch(url);
  const js = await res.json();
  const feeds = js.feeds || [];
  feeds.forEach(f => {
    const ts = new Date(f.created_at).toLocaleTimeString();
    if("temperature" in f){ pushPoint(tChart, ts, f.temperature); setLive("tempValue", f.temperature); }
    if("humidity" in f){ pushPoint(hChart, ts, f.humidity); setLive("humValue", f.humidity); }
    if("voltage" in f){ pushPoint(vChart, ts, f.voltage); setLive("voltValue", f.voltage); }
    if("current" in f){ pushPoint(cChart, ts, f.current); setLive("currValue", f.current); }
  });
})();

// Realtime new data
socket.on("new_data", (d) => {
  if(d.channel_id !== window.CHANNEL_ID) return;
  const ts = new Date(d.created_at || d.ts || Date.now()).toLocaleTimeString();
  if("temperature" in d){ pushPoint(tChart, ts, d.temperature); setLive("tempValue", d.temperature); }
  if("humidity" in d){ pushPoint(hChart, ts, d.humidity); setLive("humValue", d.humidity); }
  if("voltage" in d){ pushPoint(vChart, ts, d.voltage); setLive("voltValue", d.voltage); }
  if("current" in d){ pushPoint(cChart, ts, d.current); setLive("currValue", d.current); }
});

// Alerts from trigger rules
socket.on("alert", (msg) => {
  if(msg.channel_id !== window.CHANNEL_ID) return;
  // Simple toast
  alert(`⚠ ${msg.message}\n${msg.field} ${msg.op} ${msg.threshold} (value: ${msg.value})`);
});

// Create rule
const ruleForm = document.getElementById("ruleForm");
if(ruleForm){
  ruleForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(ruleForm);
    const body = {
      field: fd.get("field"),
      op: fd.get("op"),
      threshold: parseFloat(fd.get("threshold")),
      message: fd.get("message") || undefined
    };
    const url = `/api/channels/${window.CHANNEL_ID}/rules?api_key=${window.WRITE_KEY}`;
    const res = await fetch(url, { method:"POST", headers:{ "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if(res.ok){ alert("Rule added!"); ruleForm.reset(); } else { alert("Failed to add rule"); }
  });
}
