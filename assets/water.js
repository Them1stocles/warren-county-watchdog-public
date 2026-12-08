(() => {
  const use = document.getElementById('water-use');
  const rows = Array.from(document.querySelectorAll('.bill-row'));
  const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  // Base charges are cents per month. Usage rates are thousandths of a dollar per 100 gallons.
  function annual(base, unit, gallons) {
    return (Number(base) * 10 + Number(unit) * (gallons / 100)) * 12 / 1000;
  }
  function draw() {
    const gallons = Number(use.value);
    const bills = rows.map(({dataset: d}) => {
      const water = annual(d.waterBase, d.waterUnit, gallons);
      const sewer = d.sewerBase === undefined ? 0 : annual(d.sewerBase, d.sewerUnit, gallons);
      return {water, sewer, total: water + sewer};
    });
    const max = Math.max(...bills.map(b => b.total));
    document.getElementById('use-label').textContent = gallons.toLocaleString('en-US');
    bills.forEach(({water, sewer, total}, index) => {
      const row = rows[index];
      const bars = row.querySelectorAll('.water-bar i');
      row.querySelector('.total').textContent = money.format(total);
      bars[0].style.width = (100 * water / max) + '%';
      if (bars.length === 2) {
        bars[1].style.width = (100 * sewer / max) + '%';
        row.querySelector('.water-value').textContent = money.format(water);
        row.querySelector('.sewer-value').textContent = money.format(sewer);
      }
    });
    document.getElementById('water-difference').textContent =
      'At ' + gallons.toLocaleString('en-US') + ' gallons a month, the city’s outside water and sewer rates cost ' +
      money.format(bills[1].total - bills[0].total) + ' more per year than its inside rates.';
  }
  use.addEventListener('change', draw);
  draw();
  use.parentElement.hidden = false;
})();
