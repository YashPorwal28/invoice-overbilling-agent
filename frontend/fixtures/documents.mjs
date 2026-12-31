// Invoices behind the fixture server. Amounts are computed in units of 1/10,000 so they add up.

const units = (text) => {
  const [whole, fraction = ""] = text.split(".");
  return BigInt(whole + fraction.padEnd(4, "0"));
};

export const cents = (value) => {
  const rounded = (value + 50n) / 100n;
  return `${rounded / 100n}.${String(rounded % 100n).padStart(2, "0")}`;
};

export const times = (quantity, price) => (units(price) * BigInt(quantity) + 50n) / 100n * 100n;
export const sum = (values) => values.reduce((a, b) => a + b, 0n);
export const percentOf = (value, percent) => (value * BigInt(percent) + 50n) / 100n;
export { units };

export const SUPPLIERS = {
  harbor: { id: "SUP-001", name: "Harbor Industrial Supply" },
  meridian: { id: "SUP-002", name: "Meridian Packaging Co." },
  calder: { id: "SUP-003", name: "Calder Fasteners Ltd" },
};

const VALVE = ["goods", "VLV-220", "Brass ball valve, 2 in", "each", "12.40"];
const GASKET = ["goods", "GSK-014", "PTFE gasket kit", "kit", "4.25"];
const line = ([kind, sku, description, unit, price], quantity, unitPrice = price) => ({
  kind, sku, description, unit, quantity: String(quantity), unit_price: unitPrice,
});
const fee = (description, amount) => line(["fee", null, description, "each", amount], 1);

function document(id, supplier, number, date, po, taxPercent, lines) {
  const priced = lines.map((l, i) => ({ line_no: i + 1, ...l, amount: cents(times(l.quantity, l.unit_price)) }));
  const subtotal = sum(priced.map((l) => units(l.amount)));
  const tax = units(cents(percentOf(subtotal, taxPercent)));
  return {
    id,
    supplier: SUPPLIERS[supplier],
    extracted: {
      invoice_number: number,
      supplier_name: SUPPLIERS[supplier].name,
      invoice_date: date,
      po_reference: po,
      currency: "USD",
      lines: priced,
      subtotal: cents(subtotal),
      tax_rate_percent: String(taxPercent),
      tax: cents(tax),
      total: cents(subtotal + tax),
      notes: "",
    },
  };
}

const clean = [line(VALVE, 300), line(GASKET, 100)];

export const DOCUMENTS = [
  document("inv-0001", "harbor", "HIS-20418", "2026-03-14", "PO-7731", 8, [
    line(VALVE, 500), line(GASKET, 240), fee("Pallet handling fee", "85.00"),
  ]),
  document("inv-0002", "meridian", "MP-88102", "2026-03-11", "PO-7702", 0, [
    line(["goods", "CTN-040", "Corrugated carton, 40 cm", "each", "0.8450"], 1200),
  ]),
  document("inv-0003", "calder", "CF-5521", "2026-03-09", "PO-7690", 0, [
    line(["goods", "BLT-M8", "Hex bolt M8 x 40, zinc", "each", "0.1250"], 2000),
  ]),
  document("inv-0004", "harbor", "HIS-20391", "2026-02-20", "PO-7655", 8, clean),
  document("inv-0005", "meridian", "MP-88140", "2026-03-18", "PO-7744", 0, [
    line(["goods", "WRP-500", "Stretch wrap, 500 mm roll", "roll", "1.20"], 3000),
  ]),
  document("inv-0006", "calder", "CF-5530", "2026-03-20", "PO-7751", 0, [
    line(["goods", "NUT-M8", "Hex nut M8, zinc", "each", "0.0400"], 5000),
  ]),
  document("inv-0004-price", "harbor", "HIS-20391", "2026-02-20", "PO-7655", 8, [
    line(VALVE, 300, "13.00"), line(GASKET, 100),
  ]),
  document("inv-0004-fee", "harbor", "HIS-20391", "2026-02-20", "PO-7655", 8, [
    ...clean, fee("Fuel surcharge", "45.00"),
  ]),
];
