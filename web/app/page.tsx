"use client";

import { useEffect, useRef, useState } from "react";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000";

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

type CartItem = {
  dish_id?: string;
  id?: string;
  name?: string;
  quantity?: number;
  price?: number;
  line_total?: number;
};

type CartData = {
  items?: CartItem[];
  total_amount?: number;
  confirmation_id?: string;
  restaurant_name?: string;
  restaurant_id?: string;
  expires_at?: string;
  requires_high_value_confirmation?: boolean;
  [key: string]: unknown;
};

type OrderData = {
  order?: {
    id?: string | number;
    status?: string;
    total_amount?: number;
    confirmation_id?: string;
    restaurant_name?: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
};

type ToolLog = {
  tool: string;
  ok: boolean;
  summary: string;
  at: string;
};

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  tools: string[];
};

type GroupOrderItem = {
  id: number;
  member_name: string;
  dish_id: string;
  dish_name?: string;
  price?: number;
  quantity: number;
};

const ORDER_STEPS = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
];

function dietBadge(vegType: string) {
  const v = vegType.toLowerCase();
  if (v.includes("jain")) {
    return {
      dot: "bg-amber-300 shadow-[0_0_8px_rgba(252,211,77,0.8)]",
      pill: "border-amber-300/30 bg-amber-300/10 text-amber-100",
    };
  }
  if (v.includes("egg")) {
    return {
      dot: "bg-yellow-300 shadow-[0_0_8px_rgba(253,224,71,0.8)]",
      pill: "border-yellow-300/30 bg-yellow-300/10 text-yellow-100",
    };
  }
  if (v.includes("non")) {
    return {
      dot: "bg-rose-400 shadow-[0_0_8px_rgba(251,113,133,0.8)]",
      pill: "border-rose-400/30 bg-rose-400/10 text-rose-100",
    };
  }
  return {
    dot: "bg-emerald-300 shadow-[0_0_8px_rgba(110,231,183,0.8)]",
    pill: "border-emerald-300/30 bg-emerald-300/10 text-emerald-100",
  };
}

function getInitials(name: string) {
  return name
    .split(" ")
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");
}

export default function HomePage() {
  const [token, setToken] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [dishes, setDishes] = useState<Dish[]>([]);
  const [selectedRestaurant, setSelectedRestaurant] =
    useState<Restaurant | null>(null);
  const [cartData, setCartData] = useState<CartData | null>(null);
  const [confirmationId, setConfirmationId] = useState("");
  const [orderData, setOrderData] = useState<OrderData | null>(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [statusTone, setStatusTone] = useState<"neutral" | "ok" | "error">(
    "neutral"
  );
  const [promptInput, setPromptInput] = useState(
    "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"
  );
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const chatAbortRef = useRef<AbortController | null>(null);
  const orderStreamAbortRef = useRef<AbortController | null>(null);
  const conversationIdRef = useRef<string>("");
  const [loading, setLoading] = useState<string | null>(null);
  const [showCartJson, setShowCartJson] = useState(false);
  const [showOrderJson, setShowOrderJson] = useState(false);
  const [showTokenInput, setShowTokenInput] = useState(false);
  const [allergensInput, setAllergensInput] = useState("peanut");
  const [budget, setBudget] = useState(500);
  const [logs, setLogs] = useState<ToolLog[]>([]);

  // Bonus: Voice out toggle, time/weather suggestions, group orders
  const [voiceOutEnabled, setVoiceOutEnabled] = useState(false);
  const [isListening, setIsListening] = useState(false);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [groupModalOpen, setGroupModalOpen] = useState(false);
  const [groupCode, setGroupCode] = useState("");
  const [groupItems, setGroupItems] = useState<GroupOrderItem[]>([]);
  const [groupMemberName, setGroupMemberName] = useState("Friend");
  const [groupDishName, setGroupDishName] = useState("");

  // Added M1 Auth & Profile state without altering existing state above
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [profileOpen, setProfileOpen] = useState(false);
  const [authName, setAuthName] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authAddress, setAuthAddress] = useState("MG Road, Bengaluru");
  const [authError, setAuthError] = useState("");
  const [userProfile, setUserProfile] = useState<{
    id?: string | number;
    name?: string;
    email?: string;
    address?: string;
    city?: string;
    diet?: string;
    allergens?: string[] | string;
    default_budget?: number;
  } | null>(null);

  const allergensList = allergensInput
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);

  function setStatus(
    msg: string,
    tone: "neutral" | "ok" | "error" = "neutral"
  ) {
    setStatusMsg(msg);
    setStatusTone(tone);
  }

  function stopStreaming() {
    chatAbortRef.current?.abort();
    chatAbortRef.current = null;
    setIsStreaming(false);
  }

  function speakText(text: string) {
    if (!voiceOutEnabled || typeof window === "undefined") return;
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text.replace(/[*_`#]/g, ""));
    utter.lang = "en-IN";
    window.speechSynthesis.speak(utter);
  }

  function startVoiceInput() {
    if (typeof window === "undefined") return;
    const w = window as unknown as {
      SpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        onresult:
          | ((e: {
              results?: ArrayLike<ArrayLike<{ transcript?: string }>>;
            }) => void)
          | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
      };
      webkitSpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        onresult:
          | ((e: {
              results?: ArrayLike<ArrayLike<{ transcript?: string }>>;
            }) => void)
          | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
      };
    };
    const Rec = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!Rec) {
      setStatus("Voice input is not supported in this browser.", "error");
      return;
    }
    const rec = new Rec();
    rec.lang = "en-IN";
    rec.interimResults = false;
    setIsListening(true);
    rec.onresult = (e) => {
      const transcript = e.results?.[0]?.[0]?.transcript || "";
      if (transcript) {
        setPromptInput((prev) => (prev ? `${prev} ${transcript}` : transcript));
      }
    };
    rec.onerror = () => setIsListening(false);
    rec.onend = () => setIsListening(false);
    rec.start();
  }

  // G3: Live order tracking via SSE
  function attachOrderStream(
    orderId: string | number,
    activeToken: string,
    assistantMsgId: string
  ) {
    orderStreamAbortRef.current?.abort();
    const controller = new AbortController();
    orderStreamAbortRef.current = controller;

    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/orders/${orderId}/stream`, {
          headers: { Authorization: `Bearer ${activeToken}` },
          signal: controller.signal,
        });
        if (!res.ok || !res.body) return;
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split("\n\n");
          buffer = frames.pop() || "";
          for (const frame of frames) {
            const line = frame.split("\n").find((l) => l.startsWith("data: "));
            if (!line) continue;
            let evt: Record<string, unknown>;
            try {
              evt = JSON.parse(line.slice(6));
            } catch {
              continue;
            }
            if (
              evt.type === "order_status" &&
              evt.order &&
              typeof evt.order === "object"
            ) {
              const nextOrder = evt.order as OrderData["order"];
              const nextStatus = String(nextOrder?.status || "PLACED");
              setOrderData((prev) => ({ ...(prev || {}), order: nextOrder }));
              setChatMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId
                    ? {
                        ...m,
                        text: `${m.text}\nLive update: Order #${orderId} is now **${nextStatus.replaceAll("_", " ")}**.`,
                      }
                    : m
                )
              );
            }
          }
        }
      } catch {
        // Ignore abort or transient stream errors
      }
    })();
  }

  function deriveCityFromAddress(address: string, fallback: string) {
    const addr = address.toLowerCase();
    const knownCities: Record<string, string> = {
      lucknow: "Lucknow",
      gomtinagar: "Lucknow",
      "gomti nagar": "Lucknow",
      bengaluru: "Bengaluru",
      bangalore: "Bengaluru",
      mumbai: "Mumbai",
      delhi: "Delhi",
      hyderabad: "Hyderabad",
      chennai: "Chennai",
      pune: "Pune",
      kolkata: "Kolkata",
    };
    for (const [key, value] of Object.entries(knownCities)) {
      if (addr.includes(key)) return value;
    }
    return fallback;
  }

  function requireAuth(actionLabel = "continue") {
    if (!token || !userProfile) {
      setAuthMode("login");
      setAuthError("");
      setAuthModalOpen(true);
      setStatus(`Please sign in or sign up to ${actionLabel}.`, "error");
      return false;
    }
    return true;
  }

  function applyProfileToUi(profile: {
    name?: string;
    email?: string;
    address?: string;
    city?: string;
    diet?: string;
    allergens?: string[] | string;
    default_budget?: number;
  }) {
    setUserProfile(profile);
    if (profile.city) setCity(profile.city);
    if (typeof profile.address === "string") setAuthAddress(profile.address);
    if (profile.diet) {
      setDiet(profile.diet === "non-veg" ? "nonveg" : profile.diet);
    }
    if (Array.isArray(profile.allergens)) {
      setAllergensInput(profile.allergens.join(", "));
    } else if (
      typeof profile.allergens === "string" &&
      profile.allergens.trim()
    ) {
      try {
        const parsed = JSON.parse(profile.allergens);
        if (Array.isArray(parsed)) setAllergensInput(parsed.join(", "));
      } catch {
        setAllergensInput(profile.allergens);
      }
    }
    if (typeof profile.default_budget === "number") {
      setBudget(profile.default_budget);
    }
  }

  async function fetchProfile(activeToken: string) {
    try {
      const res = await fetch(`${API_BASE}/api/profile`, {
        headers: { Authorization: `Bearer ${activeToken}` },
      });
      if (!res.ok) return;
      const profile = await res.json();
      applyProfileToUi(profile);
    } catch {
      // Ignore transient hydration errors
    }
  }

  async function fetchSuggestions(activeCity: string) {
    try {
      const res = await fetch(
        `${API_BASE}/api/suggestions?city=${encodeURIComponent(activeCity)}`
      );
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.suggestions)) {
        setSuggestions(data.suggestions);
      }
    } catch {
      // Ignore
    }
  }

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setAuthError("");
    setLoading("auth");
    setStatus(authMode === "signup" ? "Creating account..." : "Signing in...");
    try {
      const endpoint =
        authMode === "signup" ? "/api/auth/signup" : "/api/auth/login";
      const resolvedCity =
        authMode === "signup"
          ? deriveCityFromAddress(authAddress, city)
          : city;
      const payload =
        authMode === "signup"
          ? {
              name: authName.trim() || "Twiggy User",
              email: authEmail.trim(),
              password: authPassword,
              city: resolvedCity,
              address: authAddress.trim(),
              diet,
              allergens: allergensList,
              default_budget: Number(budget) || 500,
            }
          : {
              email: authEmail.trim(),
              password: authPassword,
            };

      const res = await fetch(`${API_BASE}${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok || !data.token) {
        const detail =
          res.status === 409
            ? `${data.detail || "Email already registered."} Switch to Log In.`
            : data.detail || `Auth failed (${res.status})`;
        throw new Error(detail);
      }

      setToken(data.token);
      if (typeof window !== "undefined") {
        window.localStorage.setItem("twiggy_token", data.token);
      }
      setCartData(null);
      setConfirmationId("");
      setOrderData(null);

      if (data.user) {
        applyProfileToUi(data.user);
      } else {
        await fetchProfile(data.token);
      }
      if (authMode === "signup") {
        setCity(resolvedCity);
      }

      setAuthError("");
      setAuthModalOpen(false);
      setAuthPassword("");
      setStatus(
        `Signed in as ${data.user?.name || authEmail.trim()}`,
        "ok"
      );
      pushLog(endpoint, true, data.user?.email || authEmail.trim());
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Authentication failed.";
      setAuthError(msg);
      setStatus(msg, "error");
      pushLog("auth", false, msg);
    } finally {
      setLoading(null);
    }
  }

  async function handleSaveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (!requireAuth("save your profile")) return;
    setLoading("profile");
    setStatus("Saving profile...");
    try {
      const resolvedCity = deriveCityFromAddress(authAddress, city);
      const res = await fetch(`${API_BASE}/api/profile`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          city: resolvedCity,
          address: authAddress,
          diet,
          allergens: allergensList,
          default_budget: Number(budget) || 500,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `Profile update failed (${res.status})`);
      }
      applyProfileToUi(data);
      setCity(resolvedCity);
      setProfileOpen(false);
      setStatus("Profile saved.", "ok");
      pushLog("PATCH /api/profile", true, `${diet} · ₹${budget}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Profile update failed.";
      setStatus(msg, "error");
      pushLog("PATCH /api/profile", false, msg);
    } finally {
      setLoading(null);
    }
  }

  function handleLogout() {
    orderStreamAbortRef.current?.abort();
    if (typeof window !== "undefined") {
      window.localStorage.removeItem("twiggy_token");
    }
    setToken("");
    setUserProfile(null);
    setCartData(null);
    setConfirmationId("");
    setOrderData(null);
    setStatus("Signed out.", "neutral");
  }

  useEffect(() => {
    if (!conversationIdRef.current) {
      conversationIdRef.current = `conv-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    }
    if (typeof window === "undefined") return;
    const saved = window.localStorage.getItem("twiggy_token");
    if (saved) {
      setToken(saved);
      fetchProfile(saved);
    }
    return () => {
      orderStreamAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    fetchSuggestions(city);
  }, [city]);

  async function handleClearCart() {
    if (!requireAuth("clear your cart")) return;
    const res = await fetch(`${API_BASE}/api/cart`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      const txt = await res.text();
      setStatus(`Clear failed (${res.status}): ${txt}`, "error");
      return;
    }
    setCartData(null);
    setConfirmationId("");
    setOrderData(null);
    setStatus("Cart cleared in DB.", "ok");
    pushLog("DELETE /api/cart", true, "cleared");
  }

  // Bonus: Group orders
  async function handleCreateGroupOrder() {
    if (!requireAuth("create a group order")) return;
    const q = selectedRestaurant?.id
      ? `?restaurant_id=${encodeURIComponent(selectedRestaurant.id)}`
      : "";
    const res = await fetch(`${API_BASE}/api/group-orders${q}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      setStatus("Could not create group order.", "error");
      return;
    }
    const data = await res.json();
    setGroupCode(data.code || "");
    setGroupDishName("");
    setGroupItems([]);
    setGroupModalOpen(true);
    setStatus(`Group link ready: /group/${data.code}`, "ok");
  }

  async function refreshGroupOrder(code: string) {
    if (!code) return;
    const res = await fetch(
      `${API_BASE}/api/group-orders/${encodeURIComponent(code)}`
    );
    if (!res.ok) return;
    const data = await res.json();
    setGroupItems(Array.isArray(data.items) ? data.items : []);
  }

  async function handleAddGroupItem(e: React.FormEvent) {
    e.preventDefault();
    const trimmedName = groupDishName.trim();
    if (!groupCode || !trimmedName) return;

    const matchedDish = dishes.find(
      (d) => d.name.toLowerCase() === trimmedName.toLowerCase()
    );

    const res = await fetch(
      `${API_BASE}/api/group-orders/${encodeURIComponent(groupCode)}/items`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          member_name: groupMemberName.trim() || "Friend",
          dish_id: matchedDish?.id,
          dish_name: trimmedName,
          quantity: 1,
        }),
      }
    );
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatus(err.detail || "Could not add dish to group order.", "error");
      return;
    }
    setGroupDishName("");
    await refreshGroupOrder(groupCode);
  }

  async function handleMergeGroupToCart() {
    if (!requireAuth("merge group order") || !groupCode) return;
    const res = await fetch(
      `${API_BASE}/api/group-orders/${encodeURIComponent(groupCode)}/merge-to-cart`,
      {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      }
    );
    if (!res.ok) {
      setStatus("Group cart merge failed.", "error");
      return;
    }
    setGroupModalOpen(false);
    setStatus("Group items merged into your cart. Preview to confirm.", "ok");
    await handlePreview();
  }

  async function handleStreamChat() {
    if (!requireAuth("use Genie chat")) return;
    const prompt = promptInput.trim();
    if (!prompt || isStreaming) return;

    const conversationId =
      conversationIdRef.current ||
      (conversationIdRef.current = `conv-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`);

    const userMsgId = `u-${Date.now()}`;
    const assistantMsgId = `a-${Date.now() + 1}`;
    setChatMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", text: prompt, tools: [] },
      { id: assistantMsgId, role: "assistant", text: "", tools: [] },
    ]);
    setPromptInput("");

    const controller = new AbortController();
    chatAbortRef.current = controller;
    setIsStreaming(true);
    setStatus("Streaming Genie response...");

    let placedOrderInTurn = false;
    let sawErrorInTurn = false;
    let finalAssistantText = "";

    try {
      const res = await fetch(`${API_BASE}/api/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        signal: controller.signal,
        body: JSON.stringify({
          message: prompt,
          conversation_id: conversationId,
          session_id: conversationId,
          city,
          diet,
          allergens: allergensList,
          budget: Number(budget) || 500,
        }),
      });

      if (!res.ok || !res.body) {
        throw new Error(`HTTP ${res.status} on /api/chat`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";

        for (const frame of frames) {
          const line = frame.split("\n").find((l) => l.startsWith("data: "));
          if (!line) continue;

          let evt: Record<string, unknown>;
          try {
            evt = JSON.parse(line.slice(6));
          } catch {
            continue;
          }

          const kind = String(evt.type || "");
          if (kind === "status" && typeof evt.text === "string") {
            setStatus(evt.text);
          } else if (kind === "tool_call" && typeof evt.tool === "string") {
            const toolName = evt.tool;
            const label =
              typeof evt.label === "string" && evt.label ? evt.label : toolName;
            setStatus(`Running ${label}...`);
            setChatMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, tools: [...m.tools, `→ ${label}`] }
                  : m
              )
            );
          } else if (kind === "tool_result" && typeof evt.tool === "string") {
            const toolName = evt.tool;
            const summary = String(evt.summary || "ok");
            const label =
              typeof evt.label === "string" && evt.label
                ? evt.label
                : `${toolName} (${summary})`;
            pushLog(toolName, true, summary);
            if (
              toolName === "place_order" &&
              !summary.toLowerCase().includes("err")
            ) {
              placedOrderInTurn = true;
              setCartData(null);
              setConfirmationId("");
            }
            setChatMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, tools: [...m.tools, `✓ ${label}`] }
                  : m
              )
            );
          } else if (
            kind === "cart_update" &&
            evt.data &&
            typeof evt.data === "object"
          ) {
            const preview = evt.data as CartData;
            const items = Array.isArray(preview.items) ? preview.items : [];
            if (items.length === 0 && !preview.confirmation_id) {
              setCartData(null);
              setConfirmationId("");
            } else {
              setCartData(preview);
              setConfirmationId(String(preview.confirmation_id || ""));
            }
          } else if (
            kind === "order_placed" &&
            evt.data &&
            typeof evt.data === "object"
          ) {
            const rawData = evt.data as Record<string, unknown>;
            const nestedOrder =
              rawData.order && typeof rawData.order === "object"
                ? (rawData.order as OrderData["order"])
                : (rawData as OrderData["order"]);
            const normalizedOrder: OrderData = {
              ...rawData,
              order: nestedOrder,
            };
            placedOrderInTurn = true;
            setOrderData(normalizedOrder);
            setCartData(null);
            setConfirmationId("");
            const oid = nestedOrder?.id ?? "";
            setStatus(oid ? `Order #${oid} placed!` : "Order placed!", "ok");
            pushLog("order_placed", true, oid ? `order #${oid}` : "placed");
            if (oid) {
              attachOrderStream(oid, token, assistantMsgId);
            }
          } else if (kind === "error") {
            const errText =
              typeof evt.text === "string" && evt.text.trim()
                ? evt.text.trim()
                : "Genie encountered an error.";
            sawErrorInTurn = true;
            setConfirmationId("");
            setStatus(errText, "error");
            setChatMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, text: m.text || errText }
                  : m
              )
            );
          } else if (kind === "token" && typeof evt.text === "string") {
            const chunk = evt.text;
            finalAssistantText += chunk;
            setChatMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId ? { ...m, text: m.text + chunk } : m
              )
            );
          } else if (kind === "done") {
            if (finalAssistantText) {
              speakText(finalAssistantText);
            }
            if (!placedOrderInTurn && !sawErrorInTurn) {
              setStatus(
                "Preview ready · review cart & click Place Order.",
                "ok"
              );
            }
          }
        }
      }
    } catch (err) {
      const msg =
        err instanceof DOMException && err.name === "AbortError"
          ? "Stream stopped."
          : err instanceof Error
            ? err.message
            : "Stream failed.";
      setStatus(msg, "error");
      setChatMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId ? { ...m, text: m.text || msg } : m
        )
      );
    } finally {
      chatAbortRef.current = null;
      setIsStreaming(false);
    }
  }

  function pushLog(tool: string, ok: boolean, summary: string) {
    const at = new Date().toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    setLogs((prev) => [{ tool, ok, summary, at }, ...prev].slice(0, 6));
  }

  async function createEvalToken() {
    setLoading("token");
    setStatus("Creating session token...");
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);

    try {
      const res = await fetch(`${API_BASE}/api/eval/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          diet,
          allergens: allergensList,
          city,
          budget: Number(budget) || 500,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.token) {
        setStatus("Failed to get eval token.", "error");
        pushLog("POST /api/eval/token", false, `HTTP ${res.status}`);
        return;
      }
      setToken(data.token);
      setStatus(`Session ready · ${diet} in ${city}`, "ok");
      pushLog(
        "POST /api/eval/token",
        true,
        `${diet} · ${city} · ₹${budget || 500} cap`
      );
    } catch (err) {
      const msg =
        err instanceof DOMException && err.name === "AbortError"
          ? "Token request timed out (10s). Check backend / Neon DB."
          : err instanceof Error
            ? err.message
            : "Network error.";
      setStatus(msg, "error");
      pushLog("POST /api/eval/token", false, msg);
    } finally {
      clearTimeout(timeout);
      setLoading(null);
    }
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
      throw new Error(
        parsed?.message || parsed?.error || `Tool error on ${name}`
      );
    }
    return parsed;
  }

  async function handleSearch() {
    if (!requireAuth("explore restaurants")) return;
    setLoading("search");
    setStatus(`Finding open restaurants in ${city}...`);
    try {
      const data = await callMcp("search_restaurants", {
        city,
        open_only: true,
      });
      const list = data.restaurants || [];
      setRestaurants(list);
      setDishes([]);
      setSelectedRestaurant(null);
      setStatus(`Found ${list.length} open spots in ${city}`, "ok");
      pushLog("search_restaurants", true, `${list.length} results`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Search failed.";
      setStatus(msg, "error");
      pushLog("search_restaurants", false, msg);
    } finally {
      setLoading(null);
    }
  }

  async function handleMenu(restaurant: Restaurant) {
    if (!requireAuth("view menus")) return;
    setLoading(`menu:${restaurant.id}`);
    setSelectedRestaurant(restaurant);
    setStatus(`Opening ${restaurant.name}...`);
    try {
      const data = await callMcp("get_menu", { restaurant_id: restaurant.id });
      const list = data.dishes || [];
      setDishes(list);
      setStatus(`${list.length} dishes loaded from ${restaurant.name}`, "ok");
      pushLog("get_menu", true, `${restaurant.id} · ${list.length} dishes`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to load menu.";
      setStatus(msg, "error");
      pushLog("get_menu", false, msg);
    } finally {
      setLoading(null);
    }
  }

  async function handleAdd(dish: Dish) {
    if (!requireAuth("add items to cart")) return;
    setLoading(`add:${dish.id}`);
    setStatus(`Adding ${dish.name}...`);
    try {
      const data = (await callMcp("add_to_cart", {
        dish_id: dish.id,
        quantity: 1,
      })) as CartData;
      setCartData(data);
      setConfirmationId("");
      setStatus(`Added ${dish.name} · ₹${data.total_amount ?? 0}`, "ok");
      pushLog("add_to_cart", true, `${dish.id} · ₹${data.total_amount ?? 0}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to add item.";
      setStatus(msg, "error");
      pushLog("add_to_cart", false, msg);
    } finally {
      setLoading(null);
    }
  }

  async function handlePreview() {
    if (!requireAuth("preview your order")) return;
    setLoading("preview");
    setStatus("Checking cart & guardrails...");
    try {
      const data = (await callMcp("preview_order", {})) as CartData;
      setCartData(data);
      setConfirmationId(data.confirmation_id || "");
      setStatus(`Ready to place · confirmation issued`, "ok");
      pushLog("preview_order", true, `id ${data.confirmation_id ?? "none"}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Preview failed.";
      setStatus(msg, "error");
      pushLog("preview_order", false, msg);
    } finally {
      setLoading(null);
    }
  }

  async function handlePlaceOrder() {
    if (!requireAuth("place an order")) return;
    if (!confirmationId) {
      setStatus("Preview order first to confirm.", "error");
      return;
    }
    setLoading("place");
    setStatus("Placing your order...");
    try {
      const subtotal = Number(cartData?.total_amount || 0);
      const confirmHigh =
        subtotal > 2000 || Boolean(cartData?.requires_high_value_confirmation);
      const data = (await callMcp("place_order", {
        confirmation_id: confirmationId,
        confirm_high_value: confirmHigh,
      })) as OrderData;
      setOrderData(data);
      setCartData(null);
      setConfirmationId("");
      const oid = data.order?.id ?? "";
      setStatus(`Order #${oid} confirmed!`, "ok");
      pushLog("place_order", true, `order #${oid || "?"}`);
      if (oid) {
        const lastAssistantId =
          [...chatMessages].reverse().find((m) => m.role === "assistant")?.id ||
          `order-${oid}`;
        attachOrderStream(oid, token, lastAssistantId);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Order failed.";
      setStatus(msg, "error");
      pushLog("place_order", false, msg);
    } finally {
      setLoading(null);
    }
  }

  const orderStatus = (orderData?.order?.status || "PLACED").toUpperCase();
  const activeStepIndex = Math.max(0, ORDER_STEPS.indexOf(orderStatus));
  const cartItems = Array.isArray(cartData?.items) ? cartData.items : [];
  const activeDiet = dietBadge(diet);

  const glassCard =
    "rounded-[28px] border border-white/20 bg-white/[0.08] shadow-[0_20px_50px_rgba(0,0,0,0.45),inset_0_1px_0_rgba(255,255,255,0.28)] backdrop-blur-2xl";
  const glassSubCard =
    "rounded-[22px] border border-white/15 bg-white/[0.06] shadow-[0_10px_30px_rgba(0,0,0,0.28),inset_0_1px_0_rgba(255,255,255,0.2)] backdrop-blur-xl";

  return (
    <div className="relative min-h-screen overflow-x-hidden bg-[#070b14] text-white selection:bg-cyan-300/30">
      <div className="pointer-events-none fixed inset-0 -z-10 overflow-hidden">
        <div className="absolute -top-32 -left-24 h-[520px] w-[520px] rounded-full bg-gradient-to-br from-cyan-400/30 via-blue-500/20 to-transparent blur-[110px]" />
        <div className="absolute top-1/4 -right-32 h-[540px] w-[540px] rounded-full bg-gradient-to-bl from-fuchsia-400/25 via-indigo-500/20 to-transparent blur-[120px]" />
        <div className="absolute -bottom-36 left-1/3 h-[480px] w-[620px] rounded-full bg-gradient-to-t from-amber-400/20 via-orange-500/15 to-transparent blur-[120px]" />
        <div className="absolute inset-0 bg-[radial-gradient(rgba(255,255,255,0.06)_1px,transparent_1px)] [background-size:28px_28px] opacity-30" />
      </div>

      <div className="sticky top-4 z-30 mx-auto max-w-7xl px-4 sm:px-6">
        <header className="flex flex-wrap items-center justify-between gap-4 rounded-full border border-white/20 bg-white/[0.09] px-5 py-3 shadow-[0_16px_40px_rgba(0,0,0,0.45),inset_0_1px_0_rgba(255,255,255,0.32)] backdrop-blur-2xl">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-white/40 bg-gradient-to-br from-white/35 via-cyan-200/25 to-orange-300/30 text-base font-black text-white shadow-[0_6px_20px_rgba(255,255,255,0.18),inset_0_1px_1px_rgba(255,255,255,0.6)]">
              T
            </div>
            <div>
              <h1 className="text-sm font-semibold tracking-tight text-white">
                Twiggy <span className="text-cyan-200">Genie</span>
              </h1>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              onClick={() => {
                setAuthError("");
                setAuthModalOpen(true);
              }}
              className="rounded-full border border-white/25 bg-white/10 px-3 py-1.5 font-medium text-white transition hover:bg-white/20"
            >
              {userProfile?.email
                ? userProfile.name || userProfile.email
                : "Sign In / Sign Up"}
            </button>
            {token && (
              <>
                <button
                  type="button"
                  onClick={() => setProfileOpen(true)}
                  className="rounded-full border border-cyan-200/35 bg-cyan-300/10 px-3 py-1.5 font-medium text-cyan-100 transition hover:bg-cyan-300/20"
                >
                  Profile
                </button>
                <button
                  type="button"
                  onClick={handleCreateGroupOrder}
                  className="rounded-full border border-fuchsia-200/35 bg-fuchsia-300/10 px-3 py-1.5 font-medium text-fuchsia-100 transition hover:bg-fuchsia-300/20"
                >
                  Group Order
                </button>
                <button
                  type="button"
                  onClick={handleLogout}
                  className="rounded-full border border-white/15 bg-white/[0.05] px-3 py-1.5 text-white/75 transition hover:bg-white/10 hover:text-white"
                >
                  Sign out
                </button>
              </>
            )}
            <span className="flex items-center gap-1.5 rounded-full border border-white/20 bg-white/[0.07] px-3 py-1.5 text-white/85 backdrop-blur-md">
              <span
                className={`h-2 w-2 rounded-full ${
                  token
                    ? "bg-emerald-300 shadow-[0_0_10px_#6ee7b7]"
                    : "bg-white/40"
                }`}
              />
              {token ? "Live Token" : "Disconnected"}
            </span>
            <span className="rounded-full border border-white/20 bg-white/[0.07] px-3 py-1.5 text-white/85 backdrop-blur-md">
              {city}
            </span>
            <span
              className={`flex items-center gap-1.5 rounded-full border px-3 py-1.5 font-medium capitalize backdrop-blur-md ${activeDiet.pill}`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${activeDiet.dot}`} />
              {diet}
            </span>
            {(allergensList.length > 0 || budget > 0) && (
              <span className="hidden rounded-full border border-white/15 bg-white/[0.05] px-3 py-1.5 text-white/65 sm:inline">
                {[
                  ...allergensList.map((a) => `No ${a}s`),
                  budget > 0 ? `₹${budget}` : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            )}
          </div>
        </header>
      </div>

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-8 sm:px-6">
        <section className={`${glassCard} p-5 sm:p-6`}>
          <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex flex-wrap items-center gap-3">
              <div className="flex items-center gap-2.5 rounded-2xl border border-white/20 bg-black/20 px-3.5 py-2.5 shadow-[inset_0_1px_1px_rgba(255,255,255,0.12)]">
                <span className="text-[10px] font-semibold uppercase tracking-widest text-white/50">
                  City
                </span>
                <input
                  className="w-28 bg-transparent text-sm font-medium text-white outline-none placeholder:text-white/35"
                  value={city}
                  onChange={(e) => setCity(e.target.value)}
                  placeholder="City"
                />
              </div>

              <div className="flex items-center gap-2.5 rounded-2xl border border-white/20 bg-black/20 px-3.5 py-2.5 shadow-[inset_0_1px_1px_rgba(255,255,255,0.12)]">
                <span className="text-[10px] font-semibold uppercase tracking-widest text-white/50">
                  Diet
                </span>
                <select
                  className="bg-transparent text-sm font-medium text-white outline-none"
                  value={diet}
                  onChange={(e) => setDiet(e.target.value)}
                >
                  <option className="bg-slate-900 text-white" value="veg">
                    Veg
                  </option>
                  <option className="bg-slate-900 text-white" value="jain">
                    Jain
                  </option>
                  <option
                    className="bg-slate-900 text-white"
                    value="eggetarian"
                  >
                    Eggetarian
                  </option>
                  <option className="bg-slate-900 text-white" value="nonveg">
                    Non-veg
                  </option>
                </select>
              </div>

              <div className="flex items-center gap-2.5 rounded-2xl border border-white/20 bg-black/20 px-3.5 py-2.5 shadow-[inset_0_1px_1px_rgba(255,255,255,0.12)]">
                <span className="text-[10px] font-semibold uppercase tracking-widest text-white/50">
                  Allergens
                </span>
                <input
                  className="w-28 bg-transparent text-sm font-medium text-white outline-none placeholder:text-white/35"
                  value={allergensInput}
                  onChange={(e) => setAllergensInput(e.target.value)}
                  placeholder="e.g. peanut"
                />
              </div>

              <div className="flex items-center gap-2.5 rounded-2xl border border-white/20 bg-black/20 px-3.5 py-2.5 shadow-[inset_0_1px_1px_rgba(255,255,255,0.12)]">
                <span className="text-[10px] font-semibold uppercase tracking-widest text-white/50">
                  Budget
                </span>
                <input
                  type="number"
                  min={0}
                  className="w-20 bg-transparent text-sm font-medium text-white outline-none placeholder:text-white/35"
                  value={budget}
                  onChange={(e) => setBudget(Number(e.target.value))}
                />
              </div>

              <button
                onClick={() => setShowTokenInput((v) => !v)}
                className="rounded-2xl border border-white/20 bg-white/[0.06] px-3.5 py-2.5 text-xs font-medium text-white/80 transition hover:bg-white/[0.14] hover:text-white"
              >
                {showTokenInput ? "Hide token" : "Paste token"}
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              <button
                onClick={createEvalToken}
                disabled={loading === "token"}
                className="rounded-2xl border border-white/40 bg-white/90 px-5 py-2.5 text-sm font-semibold text-slate-950 shadow-[0_8px_24px_rgba(255,255,255,0.2)] transition hover:scale-[1.02] hover:bg-white disabled:opacity-50"
              >
                {loading === "token" ? "Generating..." : "New Eval Token"}
              </button>
              <button
                onClick={handleSearch}
                disabled={loading === "search"}
                className="rounded-2xl border border-cyan-200/40 bg-gradient-to-r from-cyan-300/80 via-sky-300/80 to-indigo-300/80 px-5 py-2.5 text-sm font-semibold text-slate-950 shadow-[0_10px_30px_rgba(103,232,249,0.28),inset_0_1px_0_rgba(255,255,255,0.7)] transition hover:scale-[1.02] hover:brightness-110 disabled:opacity-50"
              >
                {loading === "search" ? "Searching..." : "Explore Restaurants"}
              </button>
            </div>
          </div>

          {showTokenInput && (
            <input
              className="mt-4 w-full rounded-2xl border border-white/20 bg-black/25 px-4 py-3 font-mono text-xs text-white/90 placeholder:text-white/35 focus:border-cyan-300/60 focus:outline-none"
              placeholder="Paste bearer token here..."
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
          )}

          {statusMsg && (
            <div className="mt-4 flex items-center">
              <span
                className={`inline-flex items-center gap-2 rounded-full border px-4 py-1.5 text-xs font-medium backdrop-blur-md ${
                  statusTone === "ok"
                    ? "border-emerald-300/35 bg-emerald-300/10 text-emerald-100"
                    : statusTone === "error"
                      ? "border-rose-300/35 bg-rose-300/10 text-rose-100"
                      : "border-white/20 bg-white/10 text-white/80"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    statusTone === "ok"
                      ? "bg-emerald-300"
                      : statusTone === "error"
                        ? "bg-rose-300"
                        : "bg-white/60"
                  }`}
                />
                {statusMsg}
              </span>
            </div>
          )}
        </section>

        <section className={`${glassCard} p-5 sm:p-6`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold tracking-wide text-white/95">
                Genie Streaming Chat
              </h2>
              <p className="text-xs text-white/55">
                Streams tool calls, usual memory &amp; live order updates —
                stops at preview unless confirmed.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setVoiceOutEnabled((v) => !v)}
                className={`rounded-full border px-3 py-1 text-[11px] transition ${
                  voiceOutEnabled
                    ? "border-emerald-300/40 bg-emerald-300/15 text-emerald-100"
                    : "border-white/15 bg-white/[0.06] text-white/70"
                }`}
              >
                {voiceOutEnabled ? "Voice Out: ON" : "Voice Out: OFF"}
              </button>
              <button
                type="button"
                onClick={() => setPromptInput("Reorder my usual")}
                className="rounded-full border border-white/15 bg-white/[0.06] px-3 py-1 text-[11px] text-amber-200 transition hover:bg-white/[0.12]"
              >
                My usual
              </button>
              <button
                type="button"
                onClick={() =>
                  setPromptInput(
                    "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"
                  )
                }
                className="rounded-full border border-white/15 bg-white/[0.06] px-3 py-1 text-[11px] text-cyan-200 transition hover:bg-white/[0.12]"
              >
                Fill rubric prompt
              </button>
            </div>
          </div>

          {suggestions.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1.5">
              {suggestions.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  onClick={() => setPromptInput(chip)}
                  className="rounded-full border border-white/15 bg-black/25 px-3 py-1 text-[11px] text-white/75 transition hover:border-cyan-200/40 hover:text-cyan-100"
                >
                  {chip}
                </button>
              ))}
            </div>
          )}

          <div className="mt-3 flex gap-2.5">
            <input
              className="flex-1 rounded-2xl border border-white/20 bg-black/25 px-4 py-2.5 text-sm text-white placeholder:text-white/35 focus:border-cyan-300/60 focus:outline-none"
              value={promptInput}
              onChange={(e) => setPromptInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleStreamChat();
              }}
              placeholder="Ask Genie in English or Hinglish..."
            />
            <button
              type="button"
              onClick={startVoiceInput}
              className={`rounded-2xl border px-3.5 py-2.5 text-xs font-semibold transition ${
                isListening
                  ? "border-rose-300/50 bg-rose-400/25 text-rose-100"
                  : "border-white/20 bg-white/10 text-white hover:bg-white/20"
              }`}
            >
              {isListening ? "Listening..." : "Mic"}
            </button>
            {isStreaming ? (
              <button
                type="button"
                onClick={stopStreaming}
                className="rounded-2xl border border-rose-300/40 bg-rose-400/20 px-4 py-2.5 text-sm font-semibold text-rose-100 transition hover:bg-rose-400/30"
              >
                Stop
              </button>
            ) : (
              <button
                type="button"
                onClick={handleStreamChat}
                className="rounded-2xl border border-cyan-200/40 bg-gradient-to-r from-cyan-300/80 via-sky-300/80 to-indigo-300/80 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:brightness-110"
              >
                Send
              </button>
            )}
          </div>

          {chatMessages.length > 0 && (
            <div className="mt-4 max-h-64 space-y-2.5 overflow-y-auto pr-1">
              {chatMessages.map((m) => (
                <div
                  key={m.id}
                  className={`rounded-2xl border px-4 py-3 text-xs ${
                    m.role === "user"
                      ? "ml-auto max-w-2xl border-cyan-200/30 bg-cyan-300/10 text-white"
                      : "border-white/15 bg-black/25 text-white/90"
                  }`}
                >
                  <p className="whitespace-pre-wrap leading-relaxed">
                    {m.text || (isStreaming ? "Thinking..." : "")}
                  </p>
                  {m.tools.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {m.tools.map((t, i) => (
                        <span
                          key={`${m.id}-t-${i}`}
                          className="rounded-full border border-white/15 bg-white/[0.06] px-2.5 py-0.5 font-mono text-[10px] text-cyan-100"
                        >
                          {t}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        <div className="grid gap-6 lg:grid-cols-12">
          <section className={`${glassCard} flex flex-col p-5 lg:col-span-4`}>
            <div className="mb-4 flex items-center justify-between px-1">
              <h2 className="text-sm font-semibold tracking-wide text-white/95">
                Open Restaurants
              </h2>
              <span className="rounded-full border border-white/15 bg-white/10 px-2.5 py-0.5 text-[11px] font-medium text-white/75">
                {restaurants.length}
              </span>
            </div>

            {restaurants.length === 0 ? (
              <div className="flex flex-1 flex-col items-center justify-center rounded-[22px] border border-dashed border-white/20 bg-white/[0.03] px-6 py-12 text-center">
                <p className="text-sm font-medium text-white/85">
                  No restaurants loaded
                </p>
                <p className="mt-1.5 text-xs leading-relaxed text-white/50">
                  Sign in and tap{" "}
                  <span className="text-cyan-200">Explore Restaurants</span>.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {restaurants.map((r) => {
                  const isSelected = selectedRestaurant?.id === r.id;
                  return (
                    <button
                      key={r.id}
                      onClick={() => handleMenu(r)}
                      className={`group w-full rounded-[22px] border p-4 text-left transition-all duration-300 ${
                        isSelected
                          ? "scale-[1.01] border-cyan-200/60 bg-cyan-200/[0.14] shadow-[0_14px_34px_rgba(103,232,249,0.2),inset_0_1px_0_rgba(255,255,255,0.45)]"
                          : "border-white/15 bg-white/[0.05] hover:-translate-y-0.5 hover:border-white/30 hover:bg-white/[0.1]"
                      }`}
                    >
                      <div className="flex items-start gap-3">
                        <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border border-white/25 bg-gradient-to-br from-white/25 to-white/5 text-xs font-bold text-white shadow-inner">
                          {getInitials(r.name)}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-start justify-between gap-2">
                            <p className="truncate text-sm font-semibold text-white">
                              {r.name}
                            </p>
                            <span className="shrink-0 rounded-full border border-emerald-300/30 bg-emerald-300/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-100">
                              {r.rating} ★
                            </span>
                          </div>
                          <p className="mt-0.5 text-xs text-white/60">
                            {r.cuisine} · {r.id}
                          </p>
                        </div>
                      </div>
                      <p className="mt-3 line-clamp-2 text-xs leading-relaxed text-white/65">
                        {r.description}
                      </p>
                      <div className="mt-3 flex items-center justify-between border-t border-white/10 pt-2.5 text-[11px]">
                        <span className="text-white/55">
                          ~{r.estimated_eta_min ?? "?"} min
                        </span>
                        <span className="font-semibold text-cyan-200 transition group-hover:translate-x-0.5">
                          {loading === `menu:${r.id}`
                            ? "Loading..."
                            : "Open Menu →"}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </section>

          <section className={`${glassCard} flex flex-col p-5 lg:col-span-4`}>
            <div className="mb-4 flex items-center justify-between px-1">
              <h2 className="truncate text-sm font-semibold tracking-wide text-white/95">
                {selectedRestaurant ? selectedRestaurant.name : "Menu"}
              </h2>
              {dishes.length > 0 && (
                <span className="rounded-full border border-white/15 bg-white/10 px-2.5 py-0.5 text-[11px] font-medium text-white/75">
                  {dishes.length} items
                </span>
              )}
            </div>

            {dishes.length === 0 ? (
              <div className="flex flex-1 flex-col items-center justify-center rounded-[22px] border border-dashed border-white/20 bg-white/[0.03] px-6 py-12 text-center">
                <p className="text-sm font-medium text-white/85">
                  Select a restaurant
                </p>
                <p className="mt-1.5 text-xs leading-relaxed text-white/50">
                  Its diet- and allergen-filtered menu will float in here.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {dishes.map((d) => {
                  const badge = dietBadge(d.veg_type);
                  return (
                    <div
                      key={d.id}
                      className={`${glassSubCard} flex items-center justify-between gap-3 p-4 transition hover:-translate-y-0.5 hover:border-white/30 hover:bg-white/[0.1]`}
                    >
                      <div className="min-w-0 space-y-2">
                        <div className="flex items-center gap-2">
                          <span
                            className={`h-2 w-2 shrink-0 rounded-full ${badge.dot}`}
                          />
                          <p className="truncate text-sm font-semibold text-white">
                            {d.name}
                          </p>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-[11px]">
                          <span className="text-sm font-bold text-white">
                            ₹{d.price}
                          </span>
                          <span
                            className={`rounded-full border px-2 py-0.5 capitalize ${badge.pill}`}
                          >
                            {d.veg_type}
                          </span>
                          <span className="text-white/60">
                            {"🌶".repeat(
                              Math.max(1, Math.min(3, d.spice_level))
                            )}
                          </span>
                        </div>
                      </div>
                      <button
                        onClick={() => handleAdd(d)}
                        disabled={loading === `add:${d.id}`}
                        className="shrink-0 rounded-full border border-white/30 bg-white/15 px-3.5 py-2 text-xs font-semibold text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.4)] transition hover:scale-105 hover:bg-white hover:text-slate-950 disabled:opacity-50"
                      >
                        {loading === `add:${d.id}` ? "..." : "+ Add"}
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          <aside className="space-y-5 lg:col-span-4">
            <div className={`${glassCard} p-5`}>
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold tracking-wide text-white/95">
                  Your Cart
                </h2>
                <div className="flex items-center gap-1.5">
                  {cartData && (
                    <>
                      <button
                        type="button"
                        onClick={handleClearCart}
                        className="rounded-full border border-rose-300/30 bg-rose-300/10 px-2.5 py-0.5 text-[10px] font-medium text-rose-100 transition hover:bg-rose-300/20"
                      >
                        Clear
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowCartJson((v) => !v)}
                        className="rounded-full border border-white/15 bg-white/10 px-2.5 py-0.5 text-[10px] font-medium text-white/75 transition hover:bg-white/20 hover:text-white"
                      >
                        {showCartJson ? "Hide JSON" : "JSON"}
                      </button>
                    </>
                  )}
                </div>
              </div>

              {!cartData ? (
                <p className="mt-3 text-xs text-white/50">
                  Add dishes to preview totals and generate a confirmation ID.
                </p>
              ) : (
                <div className="mt-4 space-y-3.5">
                  {cartItems.length > 0 && (
                    <ul className="divide-y divide-white/10 text-xs">
                      {cartItems.map((item, idx) => (
                        <li
                          key={`${item.dish_id || item.id || idx}`}
                          className="flex items-center justify-between py-2.5"
                        >
                          <span className="text-white/90">
                            {item.name || item.dish_id || item.id}{" "}
                            <span className="text-white/45">
                              ×{item.quantity ?? 1}
                            </span>
                          </span>
                          <span className="font-semibold text-white">
                            ₹{item.line_total ?? item.price ?? 0}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}

                  <div className="flex items-center justify-between border-t border-white/15 pt-3">
                    <span className="text-xs text-white/60">Subtotal</span>
                    <span className="text-xl font-bold tracking-tight text-white">
                      ₹{cartData.total_amount ?? 0}
                    </span>
                  </div>

                  {Number(cartData.total_amount || 0) > 2000 && (
                    <div className="rounded-2xl border border-amber-300/35 bg-amber-300/10 p-3 text-xs text-amber-100">
                      High-value order (&gt; ₹2,000): second confirmation
                      enforced.
                    </div>
                  )}

                  {confirmationId && (
                    <div className="rounded-2xl border border-emerald-300/35 bg-emerald-300/10 p-3 text-xs backdrop-blur-md">
                      <p className="font-semibold text-emerald-100">
                        Single-use confirmation ready
                      </p>
                      <p className="mt-1 break-all font-mono text-[11px] text-emerald-200/90">
                        {confirmationId}
                      </p>
                    </div>
                  )}

                  <div className="grid grid-cols-2 gap-2.5 pt-1">
                    <button
                      onClick={handlePreview}
                      disabled={loading === "preview"}
                      className="rounded-2xl border border-white/25 bg-white/10 px-3 py-2.5 text-xs font-semibold text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.3)] transition hover:bg-white/20 disabled:opacity-50"
                    >
                      {loading === "preview" ? "Checking..." : "Preview Order"}
                    </button>
                    <button
                      onClick={handlePlaceOrder}
                      disabled={!confirmationId || loading === "place"}
                      className="rounded-2xl border border-emerald-200/50 bg-gradient-to-r from-emerald-300 to-teal-300 px-3 py-2.5 text-xs font-semibold text-slate-950 shadow-[0_8px_24px_rgba(110,231,183,0.28),inset_0_1px_0_rgba(255,255,255,0.75)] transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-35"
                    >
                      {loading === "place" ? "Placing..." : "Place Order"}
                    </button>
                  </div>

                  {showCartJson && (
                    <pre className="max-h-44 overflow-auto rounded-2xl border border-white/15 bg-black/35 p-3 text-[11px] text-white/80">
                      {JSON.stringify(cartData, null, 2)}
                    </pre>
                  )}
                </div>
              )}
            </div>

            <div className={`${glassCard} p-5`}>
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold tracking-wide text-white/95">
                  Order Tracker
                </h2>
                {orderData && (
                  <button
                    onClick={() => setShowOrderJson((v) => !v)}
                    className="rounded-full border border-white/15 bg-white/10 px-2.5 py-0.5 text-[10px] font-medium text-white/75 transition hover:bg-white/20 hover:text-white"
                  >
                    {showOrderJson ? "Hide JSON" : "JSON"}
                  </button>
                )}
              </div>

              {!orderData ? (
                <p className="mt-3 text-xs text-white/50">
                  Live order progress appears here once confirmed.
                </p>
              ) : (
                <div className="mt-4 space-y-4">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-mono font-semibold text-white">
                      Order #{orderData.order?.id ?? "—"}
                    </span>
                    <span className="rounded-full border border-emerald-300/35 bg-emerald-300/15 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-100">
                      {orderStatus.replaceAll("_", " ")}
                    </span>
                  </div>

                  {typeof orderData.order?.total_amount === "number" && (
                    <div className="flex items-center justify-between text-xs text-white/70">
                      <span>{orderData.order?.restaurant_name || "Total"}</span>
                      <span className="font-semibold text-white">
                        ₹{orderData.order.total_amount}
                      </span>
                    </div>
                  )}

                  <div className="grid grid-cols-5 gap-1.5">
                    {ORDER_STEPS.map((step, idx) => (
                      <div key={step} className="space-y-1.5">
                        <div
                          className={`h-1.5 rounded-full transition-all duration-500 ${
                            idx <= activeStepIndex
                              ? "bg-gradient-to-r from-cyan-300 via-sky-300 to-emerald-300 shadow-[0_0_10px_rgba(110,231,183,0.6)]"
                              : "bg-white/15"
                          }`}
                        />
                        <p className="truncate text-[9px] font-medium text-white/55">
                          {step.replaceAll("_", " ")}
                        </p>
                      </div>
                    ))}
                  </div>

                  {showOrderJson && (
                    <pre className="max-h-44 overflow-auto rounded-2xl border border-white/15 bg-black/35 p-3 text-[11px] text-white/80">
                      {JSON.stringify(orderData, null, 2)}
                    </pre>
                  )}
                </div>
              )}
            </div>

            <div className={`${glassCard} p-5`}>
              <h2 className="text-sm font-semibold tracking-wide text-white/95">
                Recent MCP Calls
              </h2>
              {logs.length === 0 ? (
                <p className="mt-2.5 text-xs text-white/50">
                  Every tool call streams into this trace.
                </p>
              ) : (
                <ul className="mt-3 space-y-2 text-[11px]">
                  {logs.map((log, i) => (
                    <li
                      key={`${log.tool}-${i}`}
                      className="flex items-center justify-between gap-2 rounded-2xl border border-white/12 bg-black/20 px-3 py-2 backdrop-blur-md"
                    >
                      <span className="flex min-w-0 items-center gap-2 truncate font-mono text-white/90">
                        <span
                          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                            log.ok
                              ? "bg-emerald-300 shadow-[0_0_6px_#6ee7b7]"
                              : "bg-rose-400 shadow-[0_0_6px_#fb7185]"
                          }`}
                        />
                        {log.tool}
                      </span>
                      <span className="shrink-0 text-white/50">
                        {log.summary}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </aside>
        </div>
      </main>

      {groupModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-md">
          <div className={`${glassCard} w-full max-w-lg space-y-4 p-6`}>
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-white">
                Group Order ·{" "}
                <span className="font-mono text-cyan-200">{groupCode}</span>
              </h2>
              <button
                type="button"
                onClick={() => setGroupModalOpen(false)}
                className="text-xs text-white/60 hover:text-white"
              >
                Close
              </button>
            </div>
            <p className="text-xs text-white/65">
              Share code{" "}
              <span className="font-mono text-white">{groupCode}</span> (path{" "}
              <span className="font-mono text-cyan-200">/group/{groupCode}</span>
              ) so friends can add dishes by name, then merge into your cart.
            </p>
            <form onSubmit={handleAddGroupItem} className="flex gap-2">
              <input
                value={groupMemberName}
                onChange={(e) => setGroupMemberName(e.target.value)}
                placeholder="Name"
                className="w-28 rounded-2xl border border-white/20 bg-black/30 px-3 py-2 text-xs text-white outline-none"
              />
              <input
                list="group-dish-options"
                value={groupDishName}
                onChange={(e) => setGroupDishName(e.target.value)}
                placeholder="Dish name (e.g. Masala Dosa)"
                className="flex-1 rounded-2xl border border-white/20 bg-black/30 px-3 py-2 text-xs text-white outline-none"
              />
              <datalist id="group-dish-options">
                {dishes.map((d) => (
                  <option key={d.id} value={d.name} />
                ))}
              </datalist>
              <button
                type="submit"
                className="rounded-2xl bg-cyan-300 px-3.5 py-2 text-xs font-semibold text-slate-950"
              >
                Add
              </button>
            </form>
            <ul className="max-h-40 space-y-1.5 overflow-auto text-xs">
              {groupItems.map((it) => (
                <li
                  key={it.id}
                  className="flex items-center justify-between rounded-xl border border-white/10 bg-black/25 px-3 py-2"
                >
                  <span>
                    <strong className="text-white">{it.member_name}</strong>:{" "}
                    {it.dish_name || it.dish_id} ×{it.quantity}
                  </span>
                  <span className="text-white/60">
                    ₹{(it.price || 0) * it.quantity}
                  </span>
                </li>
              ))}
            </ul>
            <button
              type="button"
              onClick={handleMergeGroupToCart}
              className="w-full rounded-2xl bg-emerald-300 py-2.5 text-sm font-semibold text-slate-950"
            >
              Merge Group Order into Cart
            </button>
          </div>
        </div>
      )}

      {authModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-md">
          <form
            onSubmit={handleAuthSubmit}
            className={`${glassCard} w-full max-w-md space-y-4 p-6`}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-white">
                {authMode === "signup" ? "Create Twiggy Account" : "Sign In"}
              </h2>
              <button
                type="button"
                onClick={() => {
                  setAuthError("");
                  setAuthModalOpen(false);
                }}
                className="text-xs text-white/60 hover:text-white"
              >
                Close
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2 rounded-2xl bg-black/30 p-1 text-xs">
              <button
                type="button"
                onClick={() => {
                  setAuthMode("login");
                  setAuthError("");
                }}
                className={`rounded-xl py-2 font-medium ${
                  authMode === "login"
                    ? "bg-white text-slate-950"
                    : "text-white/70"
                }`}
              >
                Log In
              </button>
              <button
                type="button"
                onClick={() => {
                  setAuthMode("signup");
                  setAuthError("");
                }}
                className={`rounded-xl py-2 font-medium ${
                  authMode === "signup"
                    ? "bg-white text-slate-950"
                    : "text-white/70"
                }`}
              >
                Sign Up
              </button>
            </div>

            {authMode === "signup" && (
              <>
                <input
                  required
                  placeholder="Full name"
                  value={authName}
                  onChange={(e) => setAuthName(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-4 py-2.5 text-sm text-white outline-none"
                />
                <input
                  placeholder="Delivery address"
                  value={authAddress}
                  onChange={(e) => setAuthAddress(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-4 py-2.5 text-sm text-white outline-none"
                />
              </>
            )}

            <input
              type="email"
              required
              placeholder="Email"
              value={authEmail}
              onChange={(e) => setAuthEmail(e.target.value)}
              className="w-full rounded-2xl border border-white/20 bg-black/30 px-4 py-2.5 text-sm text-white outline-none"
            />
            <input
              type="password"
              required
              placeholder="Password"
              value={authPassword}
              onChange={(e) => setAuthPassword(e.target.value)}
              className="w-full rounded-2xl border border-white/20 bg-black/30 px-4 py-2.5 text-sm text-white outline-none"
            />

            {authError && (
              <div className="rounded-2xl border border-rose-300/40 bg-rose-400/15 px-4 py-2.5 text-xs text-rose-100">
                {authError}
              </div>
            )}

            <button
              type="submit"
              disabled={loading === "auth"}
              className="w-full rounded-2xl bg-cyan-300 py-2.5 text-sm font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
            >
              {loading === "auth"
                ? "Please wait..."
                : authMode === "signup"
                  ? "Sign Up"
                  : "Log In"}
            </button>
          </form>
        </div>
      )}

      {profileOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-md">
          <form
            onSubmit={handleSaveProfile}
            className={`${glassCard} w-full max-w-md space-y-4 p-6`}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-white">
                Profile &amp; Preferences
              </h2>
              <button
                type="button"
                onClick={() => setProfileOpen(false)}
                className="text-xs text-white/60 hover:text-white"
              >
                Close
              </button>
            </div>

            <div className="space-y-3 text-xs">
              <label className="block space-y-1">
                <span className="text-white/60">Address</span>
                <input
                  value={authAddress}
                  onChange={(e) => setAuthAddress(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-3.5 py-2.5 text-sm text-white outline-none"
                />
              </label>

              <label className="block space-y-1">
                <span className="text-white/60">City</span>
                <input
                  value={city}
                  onChange={(e) => setCity(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-3.5 py-2.5 text-sm text-white outline-none"
                />
              </label>

              <label className="block space-y-1">
                <span className="text-white/60">Diet</span>
                <select
                  value={diet}
                  onChange={(e) => setDiet(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-slate-900 px-3.5 py-2.5 text-sm text-white outline-none"
                >
                  <option value="veg">Veg</option>
                  <option value="jain">Jain</option>
                  <option value="eggetarian">Eggetarian</option>
                  <option value="nonveg">Non-veg</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="text-white/60">
                  Allergens (comma-separated)
                </span>
                <input
                  value={allergensInput}
                  onChange={(e) => setAllergensInput(e.target.value)}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-3.5 py-2.5 text-sm text-white outline-none"
                />
              </label>

              <label className="block space-y-1">
                <span className="text-white/60">Default Budget (₹)</span>
                <input
                  type="number"
                  min={0}
                  value={budget}
                  onChange={(e) => setBudget(Number(e.target.value))}
                  className="w-full rounded-2xl border border-white/20 bg-black/30 px-3.5 py-2.5 text-sm text-white outline-none"
                />
              </label>
            </div>

            <button
              type="submit"
              disabled={loading === "profile"}
              className="w-full rounded-2xl bg-emerald-300 py-2.5 text-sm font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
            >
              {loading === "profile" ? "Saving..." : "Save Profile"}
            </button>
          </form>
        </div>
      )}
    </div>
  );
}