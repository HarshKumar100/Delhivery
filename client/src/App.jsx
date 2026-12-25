import { useEffect, useState } from "react";
import { Link, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { ArrowUpRight, Menu } from "lucide-react";
import { fetchConversations, syncNewNdrs } from "./api/client";
import CustomerChat from "./pages/CustomerChat.jsx";
import OpsConsole from "./pages/OpsConsole.jsx";

function LatestChatRedirect() {
  const navigate = useNavigate();

  useEffect(() => {
    let active = true;
    // Fire sync in background without blocking navigation
    syncNewNdrs().catch(() => {});
    fetchConversations()
      .then((convData) => {
        if (!active) return;
        const list = convData?.conversations || [];
        const latestOpen = list.find((c) => c.status === "in_progress") || list[0];
        const targetAwb = latestOpen?.awb || "DLVSB008E5B7";
        navigate(`/chat/${targetAwb}`, { replace: true });
      })
      .catch(() => {
        if (active) navigate("/chat/DLVSB008E5B7", { replace: true });
      });
    return () => {
      active = false;
    };
  }, [navigate]);

  return (
    <div className="min-h-screen bg-black flex items-center justify-center text-sm text-zinc-400">
      Opening latest order chat...
    </div>
  );
}

function HomePage() {
  const [chatPath, setChatPath] = useState("/chat");

  useEffect(() => {
    let active = true;

    const refreshLatest = () => {
      syncNewNdrs()
        .then((res) => {
          if (active && res?.latest_awb) {
            setChatPath(`/chat/${res.latest_awb}`);
            return;
          }
          return fetchConversations().then((data) => {
            if (!active) return;
            const list = data?.conversations || [];
            const latestOpen = list.find((c) => c.status === "in_progress") || list[0];
            if (latestOpen?.awb) setChatPath(`/chat/${latestOpen.awb}`);
          });
        })
        .catch(() => {});
    };

    refreshLatest();
    window.addEventListener("focus", refreshLatest);
    const timer = setInterval(refreshLatest, 5000);

    return () => {
      active = false;
      window.removeEventListener("focus", refreshLatest);
      clearInterval(timer);
    };
  }, []);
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
      <div className="absolute inset-0 z-30 flex items-center justify-center pt-28 sm:pt-36 pointer-events-none">
        <div className="pointer-events-auto flex items-center justify-center gap-4">
          <Link
            to={chatPath}
            className="inline-flex items-center gap-2 px-7 py-3.5 rounded-lg border border-white/25 bg-black/70 backdrop-blur-sm hover:bg-white/10 text-white text-sm sm:text-base font-semibold transition-colors"
          >
            Customer Chat
            <ArrowUpRight className="w-4 h-4" />
          </Link>
          <Link
            to="/ops"
            className="inline-flex items-center gap-2 px-7 py-3.5 rounded-lg bg-[#d9f93d] hover:bg-[#c8ea2b] text-black text-sm sm:text-base font-semibold transition-colors shadow-lg"
          >
            Ops Console
            <ArrowUpRight className="w-4 h-4" />
          </Link>
        </div>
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
      <Route path="/chat" element={<LatestChatRedirect />} />
      <Route path="/chat/:awb" element={<CustomerChat />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
