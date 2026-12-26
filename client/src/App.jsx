import { useEffect, useState } from "react";
import { Link, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { ArrowUpRight, Loader2, Menu, RefreshCw } from "lucide-react";
import { createDemoConversation } from "./api/client";
import CustomerChat from "./pages/CustomerChat.jsx";
import OpsConsole from "./pages/OpsConsole.jsx";

const DEMO_AWB_STORAGE_KEY = "delhivery_demo_awb";

function FreshChatRedirect() {
  const navigate = useNavigate();
  const [error, setError] = useState("");

  const startFresh = () => {
    const savedAwb = localStorage.getItem(DEMO_AWB_STORAGE_KEY);
    if (savedAwb) {
      navigate(`/chat/${savedAwb}`, { replace: true });
      return;
    }
    setError("");
    createDemoConversation()
      .then((res) => {
        if (res?.awb) {
          localStorage.setItem(DEMO_AWB_STORAGE_KEY, res.awb);
          navigate(`/chat/${res.awb}`, { replace: true });
        } else {
          setError("Could not create a fresh chat. Please retry.");
        }
      })
      .catch(() => {
        setError("Could not create a fresh chat. Please retry.");
      });
  };

  useEffect(() => {
    startFresh();
  }, []);

  if (error) {
    return (
      <div className="min-h-screen bg-black text-white flex flex-col items-center justify-center p-6 text-center">
        <p className="text-sm text-red-300 mb-4">{error}</p>
        <button
          onClick={startFresh}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-[#d9f93d] hover:bg-[#c8ea2b] text-black text-sm font-semibold transition-colors"
        >
          <RefreshCw className="w-4 h-4" />
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-black flex items-center justify-center gap-2 text-sm text-zinc-400">
      <Loader2 className="w-4 h-4 animate-spin" />
      Opening fresh order chat...
    </div>
  );
}

function HomePage() {
  const navigate = useNavigate();
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");

  const handleStartLiveChat = async () => {
    if (creating) return;
    const savedAwb = localStorage.getItem(DEMO_AWB_STORAGE_KEY);
    if (savedAwb) {
      navigate(`/chat/${savedAwb}`);
      return;
    }
    setCreating(true);
    setError("");
    try {
      const res = await createDemoConversation();
      if (res?.awb) {
        localStorage.setItem(DEMO_AWB_STORAGE_KEY, res.awb);
        navigate(`/chat/${res.awb}`);
        return;
      }
      setError("Could not start a fresh chat. Please retry.");
    } catch {
      setError("Could not start a fresh chat. Please retry.");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="min-h-screen bg-black text-white relative overflow-hidden flex flex-col justify-between select-none">
      {/* Centered Portrait Image (mix-blend-lighten makes black edges transparent so text shows right up to the visor/shoulders) */}
      <div
        className="absolute inset-0 bg-contain bg-center bg-no-repeat pointer-events-none z-10 mix-blend-lighten"
        style={{ backgroundImage: "url('/hero-bg.jpg')" }}
      />

      {/* Giant Split Typography Behind/Flanking the Portrait */}
      <div
        className="absolute inset-0 flex flex-col justify-center pointer-events-none z-0 px-6 sm:px-14 md:px-20"
        style={{ fontFamily: "'Orbitron', sans-serif" }}
      >
        <div className="w-full flex justify-start -mt-16 sm:-mt-24">
          <span className="text-[11vw] sm:text-[9.5vw] md:text-[8.5vw] font-bold tracking-wider leading-none text-white/95">
            DELHI
          </span>
        </div>
        <div className="w-full flex justify-end mt-2 sm:mt-4">
          <span className="text-[11vw] sm:text-[9.5vw] md:text-[8.5vw] font-bold tracking-wider leading-none text-white/95">
            VERY
          </span>
        </div>
      </div>

      {/* Subtle bottom vignette for text legibility */}
      <div className="absolute inset-x-0 bottom-0 h-44 bg-gradient-to-t from-black/85 via-black/35 to-transparent pointer-events-none z-20" />

      {/* Top Navigation Bar */}
      <header className="relative z-30 w-full px-6 sm:px-10 py-5 flex items-start justify-between text-xs">
        <Link to="/" className="flex items-center gap-2.5 font-semibold text-sm text-white">
          <span className="w-6 h-6 rounded bg-orange-500 text-black font-bold flex items-center justify-center text-xs">
            D
          </span>
          <span>Delhivery</span>
        </Link>

        <Link
          to="/ops"
          className="inline-flex items-center gap-2 px-3.5 py-2 rounded border border-white/20 bg-zinc-900/80 hover:bg-zinc-800 text-white text-xs font-medium tracking-wide transition-colors"
        >
          <Menu className="w-3.5 h-3.5" />
          OPS MENU
        </Link>
      </header>

      {/* Centered CTAs on Screen */}
      <div className="absolute inset-0 z-30 flex flex-col items-center justify-center pt-28 sm:pt-36 pointer-events-none">
        <div className="pointer-events-auto flex items-center justify-center gap-4">
          <button
            onClick={handleStartLiveChat}
            disabled={creating}
            className="inline-flex items-center gap-2 px-7 py-3.5 rounded-lg border border-white/25 bg-black/70 backdrop-blur-sm hover:bg-white/10 disabled:opacity-70 text-white text-sm sm:text-base font-semibold transition-colors cursor-pointer"
          >
            {creating ? (
              <>
                <Loader2 className="w-4 h-4 animate-spin" />
                Starting Chat...
              </>
            ) : (
              <>
                Customer Chat
                <ArrowUpRight className="w-4 h-4" />
              </>
            )}
          </button>
          <Link
            to="/ops"
            className="inline-flex items-center gap-2 px-7 py-3.5 rounded-lg bg-[#d9f93d] hover:bg-[#c8ea2b] text-black text-sm sm:text-base font-semibold transition-colors shadow-lg"
          >
            Ops Console
            <ArrowUpRight className="w-4 h-4" />
          </Link>
        </div>

        {error && (
          <div className="pointer-events-auto mt-3 px-4 py-2 rounded-lg bg-red-950/90 border border-red-500/40 text-xs text-red-200 flex items-center gap-3">
            <span>{error}</span>
            <button
              onClick={handleStartLiveChat}
              className="px-2.5 py-1 rounded bg-red-500/20 hover:bg-red-500/30 font-semibold"
            >
              Retry
            </button>
          </div>
        )}
      </div>

      {/* Bottom Copy */}
      <footer className="relative z-30 w-full px-6 sm:px-10 pb-8 pt-4 flex items-end justify-start">
        <p className="max-w-xs text-xs sm:text-sm leading-relaxed text-zinc-200">
          Delhivery NDR Rescue resolves failed COD deliveries in English, Hindi, Hinglish &amp; Tamil,
          pauses for human ops takeover, and syncs idempotently to TMS.
        </p>
      </footer>
    </div>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<HomePage />} />
      <Route path="/ops" element={<OpsConsole />} />
      <Route path="/chat" element={<FreshChatRedirect />} />
      <Route path="/chat/:awb" element={<CustomerChat />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
