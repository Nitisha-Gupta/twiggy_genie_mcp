"use client";

import { useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000";

type Restaurant = {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  description: string;
  rating: number;
  is_open: boolean;
  estimated_eta_min?: number;
};

type Dish = {
  id: string;
  name: string;
  price: number;
  veg_type: string;
  spice_level: number;
};

export default function HomePage() {
  const [token, setToken] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [dishes, setDishes] = useState<Dish[]>([]);
  const [selectedRestaurant, setSelectedRestaurant] = useState<string | null>(null);
  const [cartSummary, setCartSummary] = useState<string>("");
  const [confirmationId, setConfirmationId] = useState<string>("");
  const [orderOutput, setOrderOutput] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string>("");

  async function createEvalToken() {
    setStatusMsg("Requesting token...");
    const res = await fetch(`${API_BASE}/api/eval/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        diet,
        allergens: ["peanut"],
        city,
        budget: 500,
      }),
    });
    const data = await res.json();
    setToken(data.token || "");
    setStatusMsg(data.token ? "Eval token ready." : "Failed to get token.");
  }

  async function callMcp(name: string, args: Record<string, unknown> = {}) {
  const res = await fetch(`${API_BASE}/mcp`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name, arguments: args },
    }),
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} on ${name}`);
  }
  const json = await res.json();
  if (json.error) {
    throw new Error(json.error.message || `RPC error on ${name}`);
  }
  const text = json?.result?.content?.[0]?.text || "{}";
  const parsed = JSON.parse(text);
  if (json?.result?.isError || parsed?.error || parsed?.blocked) {
    throw new Error(parsed?.message || parsed?.error || `Tool error on ${name}`);
  }
  return parsed;
}

  async function handleSearch() {
    if (!token) return setStatusMsg("Get or paste a token first.");
    const data = await callMcp("search_restaurants", { city, open_only: true });
    setRestaurants(data.restaurants || []);
    setDishes([]);
    setSelectedRestaurant(null);
  }

  async function handleMenu(restaurantId: string) {
    setSelectedRestaurant(restaurantId);
    const data = await callMcp("get_menu", { restaurant_id: restaurantId });
    setDishes(data.dishes || []);
  }

  async function handleAdd(dishId: string) {
  try {
    setStatusMsg(`Adding ${dishId}...`);
    const data = await callMcp("add_to_cart", { dish_id: dishId, quantity: 1 });
    setCartSummary(JSON.stringify(data, null, 2));
    setStatusMsg(`Added ${dishId} (total ₹${data.total_amount ?? 0}).`);
  } catch (err) {
    setStatusMsg(err instanceof Error ? err.message : "Failed to add item.");
  }
}

async function handlePreview() {
  try {
    setStatusMsg("Previewing order...");
    const data = await callMcp("preview_order", {});
    setConfirmationId(data.confirmation_id || "");
    setCartSummary(JSON.stringify(data, null, 2));
    setStatusMsg(`Preview ready: ${data.confirmation_id}`);
  } catch (err) {
    setStatusMsg(err instanceof Error ? err.message : "Preview failed.");
  }
}

async function handlePlaceOrder() {
  if (!confirmationId) return setStatusMsg("Preview order first.");
  try {
    setStatusMsg("Placing order...");
    const data = await callMcp("place_order", { confirmation_id: confirmationId });
    setOrderOutput(JSON.stringify(data, null, 2));
    setConfirmationId("");
    setStatusMsg(`Order #${data.order?.id ?? ""} placed.`);
  } catch (err) {
    setStatusMsg(err instanceof Error ? err.message : "Order failed.");
  }
}

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-6 font-sans">
      <h1 className="text-2xl font-bold">Twiggy Genie Console</h1>

      <section className="grid gap-3 rounded border p-4 md:grid-cols-4">
        <input
          className="rounded border px-3 py-2 text-sm md:col-span-2"
          placeholder="Bearer token"
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
        <input
          className="rounded border px-3 py-2 text-sm"
          value={city}
          onChange={(e) => setCity(e.target.value)}
          placeholder="City"
        />
        <select
  className="rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
  value={diet}
  onChange={(e) => setDiet(e.target.value)}
>
  <option className="bg-neutral-900 text-neutral-100" value="veg">veg</option>
  <option className="bg-neutral-900 text-neutral-100" value="jain">jain</option>
  <option className="bg-neutral-900 text-neutral-100" value="eggetarian">eggetarian</option>
  <option className="bg-neutral-900 text-neutral-100" value="nonveg">nonveg</option>
</select>
        <div className="flex gap-2 md:col-span-4">
          <button onClick={createEvalToken} className="rounded bg-black px-4 py-2 text-sm text-white">
            New Eval Token
          </button>
          <button onClick={handleSearch} className="rounded border px-4 py-2 text-sm">
            Search Restaurants
          </button>
          <button onClick={handlePreview} className="rounded border px-4 py-2 text-sm">
            Preview Order
          </button>
          <button onClick={handlePlaceOrder} className="rounded bg-emerald-700 px-4 py-2 text-sm text-white">
            Place Order
          </button>
        </div>
        {statusMsg && <p className="text-sm text-neutral-600 md:col-span-4">{statusMsg}</p>}
      </section>

      <section className="grid gap-6 md:grid-cols-2">
        <div className="space-y-2">
          <h2 className="font-semibold">Restaurants ({restaurants.length})</h2>
          {restaurants.map((r) => (
            <div key={r.id} className="rounded border p-3 text-sm">
              <div className="flex items-center justify-between">
                <span className="font-medium">
                  {r.name} ({r.id})
                </span>
                <button
                  onClick={() => handleMenu(r.id)}
                  className="rounded border px-2 py-1 text-xs"
                >
                  Menu
                </button>
              </div>
              <p className="text-xs text-neutral-500">
                {r.cuisine} · {r.rating}★ · ETA ~{r.estimated_eta_min ?? "?"}m
              </p>
              <p className="mt-1 text-xs text-neutral-700">{r.description}</p>
            </div>
          ))}
        </div>

        <div className="space-y-2">
          <h2 className="font-semibold">
            Menu {selectedRestaurant ? `(${selectedRestaurant})` : ""}
          </h2>
          {dishes.map((d) => (
            <div key={d.id} className="flex items-center justify-between rounded border p-3 text-sm">
              <div>
                <p className="font-medium">{d.name}</p>
                <p className="text-xs text-neutral-500">
                  ₹{d.price} · {d.veg_type} · spice {d.spice_level}
                </p>
              </div>
              <button
                onClick={() => handleAdd(d.id)}
                className="rounded border px-2 py-1 text-xs"
              >
                Add
              </button>
            </div>
          ))}
        </div>
      </section>

      <section className="grid gap-4 md:grid-cols-2">
        <div>
          <h2 className="mb-1 text-sm font-semibold">Cart / Preview</h2>
          <pre className="overflow-auto rounded border border-neutral-700 bg-neutral-900 p-3 text-xs text-neutral-100">{cartSummary || "No cart output yet."}
          </pre>
        </div>
        <div>
          <h2 className="mb-1 text-sm font-semibold">Order Result</h2>
          <pre className="overflow-auto rounded border border-neutral-700 bg-neutral-900 p-3 text-xs text-neutral-100">{orderOutput || "No order placed yet."}
          </pre>
        </div>
      </section>
    </main>
  );
}