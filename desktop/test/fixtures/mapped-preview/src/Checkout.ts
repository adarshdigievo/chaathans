// Source-content marker for the preview privacy test.
function calculateTotal(price: number): number {
  if (price < 0) throw new Error("private diagnostic detail");
  return price;
}

function submitOrder(): void {
  calculateTotal(-1);
}

submitOrder();
