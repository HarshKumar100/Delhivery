import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import {
  CheckCheck,
  Loader2,
  MessageSquarePlus,
  Mic,
  MicOff,
  Package,
  Send,
  ShieldCheck,
  Square,
  Volume2,
  VolumeX,
} from "lucide-react";
import { createDemoConversation, fetchConversationByAwb, sendCustomerMessage } from "../api/client";

const DEMO_AWB_STORAGE_KEY = "delhivery_demo_awb";

const SpeechRecognitionAPI =
  typeof window !== "undefined"
    ? window.SpeechRecognition || window.webkitSpeechRecognition
    : null;

function mapConvLangToSpeechLang(convLang) {
  if (convLang === "hi" || convLang === "hinglish") return "hi-IN";
  if (convLang === "ta" || convLang === "tanglish") return "ta-IN";
  return "en-IN";
}

function detectReplySpeechLang(text, convLang) {
  if (/[\u0900-\u097F]/.test(text)) return "hi-IN";
  if (/[\u0B80-\u0BFF]/.test(text)) return "ta-IN";
  if (convLang === "hinglish") return "hi-IN";
  if (convLang === "tanglish") return "ta-IN";
  return "en-IN";
}

function formatTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function TypingBubble() {
  return (
    <div className="flex justify-start">
      <div className="bg-white border border-slate-200 rounded-2xl rounded-tl-sm px-4 py-3 shadow-sm flex items-center gap-1.5">
        <span className="w-2 h-2 bg-slate-400 rounded-full animate-bounce [animation-delay:-0.3s]" />
        <span className="w-2 h-2 bg-slate-400 rounded-full animate-bounce [animation-delay:-0.15s]" />
        <span className="w-2 h-2 bg-slate-400 rounded-full animate-bounce" />
      </div>
    </div>
  );
}

export default function CustomerChat() {
  const { awb } = useParams();
  const navigate = useNavigate();
  const [conversation, setConversation] = useState(null);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [creatingNew, setCreatingNew] = useState(false);
  const [error, setError] = useState("");

  // Voice states: idle | listening | processing | speaking
  const [voiceState, setVoiceState] = useState("idle");
  const [voiceMode, setVoiceMode] = useState(false); // false = Text Mode (default), true = Voice Mode
  const [speakingMsgIdx, setSpeakingMsgIdx] = useState(null);
  const [voiceMuted, setVoiceMuted] = useState(false);
  const [voiceNotice, setVoiceNotice] = useState("");
  const [voices, setVoices] = useState([]);

  const speechLang = mapConvLangToSpeechLang(conversation?.language);

  const bottomRef = useRef(null);
  const chatContainerRef = useRef(null);
  const prevMsgCountRef = useRef(0);
  const recognitionRef = useRef(null);
  const isSpeakingRef = useRef(false);
  const manualStopRef = useRef(false);
  const finalTranscriptRef = useRef("");
  const initialLoadedRef = useRef(false);
  const lastSpokenCountRef = useRef(0);

  const isOptedOut = conversation?.opted_out || conversation?.status === "opted_out";
  const isHumanTakeover = Boolean(conversation?.human_takeover);

  // Load available browser TTS voices (async via voiceschanged)
  useEffect(() => {
    if (typeof window === "undefined" || !window.speechSynthesis) return;
    const loadVoices = () => {
      setVoices(window.speechSynthesis.getVoices() || []);
    };
    loadVoices();
    window.speechSynthesis.addEventListener("voiceschanged", loadVoices);
    return () => {
      window.speechSynthesis.removeEventListener("voiceschanged", loadVoices);
      window.speechSynthesis.cancel();
    };
  }, []);

  const stopSpeaking = useCallback(() => {
    if (typeof window !== "undefined" && window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
    isSpeakingRef.current = false;
    setSpeakingMsgIdx(null);
    setVoiceState((prev) => (prev === "speaking" ? "idle" : prev));
  }, []);

  const speakAgentReply = useCallback(
    (text, overrideLang, msgIdx = null) => {
      if (!text || voiceMuted || isHumanTakeover) return;
      if (typeof window === "undefined" || !window.speechSynthesis) return;

      // Ensure mic is strictly OFF while speaking to prevent feedback loops
      if (recognitionRef.current) {
        try {
          manualStopRef.current = true;
          recognitionRef.current.stop();
        } catch {
          // ignore
        }
      }

      const activeConvLang = overrideLang || conversation?.language;
      const targetLang = detectReplySpeechLang(text, activeConvLang);
      const availableVoices = voices.length ? voices : window.speechSynthesis.getVoices();
      const langPrefix = targetLang.split("-")[0].toLowerCase();
      let matchedVoice =
        availableVoices.find((v) => v.lang.toLowerCase() === targetLang.toLowerCase()) ||
        availableVoices.find((v) => v.lang.toLowerCase().startsWith(langPrefix));

      // For Roman Hinglish/Tanglish, fall back to English voice if Hindi/Tamil TTS isn't installed
      if (!matchedVoice && !/[\u0900-\u097F\u0B80-\u0BFF]/.test(text)) {
        matchedVoice =
          availableVoices.find((v) => v.lang.toLowerCase() === "en-in") ||
          availableVoices.find((v) => v.lang.toLowerCase().startsWith("en"));
      }

      if (!matchedVoice) {
        setVoiceNotice(`Voice playback is not available for ${targetLang} on this device.`);
        return;
      }

      setVoiceNotice("");
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.voice = matchedVoice;
      utterance.lang = matchedVoice.lang;

      utterance.onstart = () => {
        isSpeakingRef.current = true;
        setSpeakingMsgIdx(msgIdx);
        setVoiceState("speaking");
      };
      utterance.onend = () => {
        isSpeakingRef.current = false;
        setSpeakingMsgIdx(null);
        setVoiceState("idle");
      };
      utterance.onerror = () => {
        isSpeakingRef.current = false;
        setSpeakingMsgIdx(null);
        setVoiceState("idle");
      };

      isSpeakingRef.current = true;
      setSpeakingMsgIdx(msgIdx);
      setVoiceState("speaking");
      window.speechSynthesis.speak(utterance);
    },
    [voiceMuted, isHumanTakeover, conversation?.language, voices]
  );

  const loadChat = async (silent = false) => {
    if (!awb) return;
    if (!silent) setLoading(true);
    try {
      const data = await fetchConversationByAwb(awb);
      const conv = data.conversation;
      if (!conv || conv.awb !== awb) {
        if (!silent) {
          setConversation(null);
          setMessages([]);
          setError(`Order ${awb} could not be verified. Please check the tracking link.`);
        }
        return;
      }
      const msgs = conv.messages || [];
      setConversation(conv);
      setMessages(msgs);
      if (!initialLoadedRef.current) {
        initialLoadedRef.current = true;
        lastSpokenCountRef.current = msgs.length;
      }
      setError("");
    } catch (err) {
      if (!silent) {
        const isSavedDemo = localStorage.getItem(DEMO_AWB_STORAGE_KEY) === awb;
        const status = err.response?.status;
        if (isSavedDemo && (status === 404 || status === 400 || status === 502)) {
          try {
            const fresh = await createDemoConversation();
            if (fresh?.awb) {
              localStorage.setItem(DEMO_AWB_STORAGE_KEY, fresh.awb);
              navigate(`/chat/${fresh.awb}`, { replace: true });
              return;
            }
          } catch {
            // Fall through to error display only if replacement creation also fails
          }
        }
        setConversation(null);
        setMessages([]);
        setError(err.response?.data?.error || "Could not load delivery chat.");
      }
    } finally {
      if (!silent) setLoading(false);
    }
  };

  const handleNewChat = async () => {
    if (creatingNew) return;
    setCreatingNew(true);
    stopSpeaking();
    localStorage.removeItem(DEMO_AWB_STORAGE_KEY);
    try {
      const fresh = await createDemoConversation();
      if (fresh?.awb) {
        localStorage.setItem(DEMO_AWB_STORAGE_KEY, fresh.awb);
        navigate(`/chat/${fresh.awb}`);
      }
    } catch {
      setError("Could not start a new chat. Please retry.");
    } finally {
      setCreatingNew(false);
    }
  };

  useEffect(() => {
    setConversation(null);
    setMessages([]);
    setError("");
    setVoiceMode(false);
    stopSpeaking();
    initialLoadedRef.current = false;
    lastSpokenCountRef.current = 0;
    prevMsgCountRef.current = 0;
    loadChat(false);
  }, [awb]);

  // Poll every 3s so ops messages appear live on the customer chat screen
  useEffect(() => {
    if (!awb) return;
    const timer = setInterval(() => {
      loadChat(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [awb]);

  useEffect(() => {
    const count = messages.length;
    const prevCount = prevMsgCountRef.current;
    prevMsgCountRef.current = count;

    if (count > prevCount || sending) {
      const el = chatContainerRef.current;
      const isInitial = prevCount === 0;
      const nearBottom = el ? el.scrollHeight - el.scrollTop - el.clientHeight < 140 : true;
      if (isInitial || sending || nearBottom) {
        bottomRef.current?.scrollIntoView({ behavior: isInitial ? "auto" : "smooth" });
      }
    }
  }, [messages.length, sending]);

  const sendTextMessage = async (rawText, viaVoice = false) => {
    const text = rawText.trim();
    if (!text || !conversation?._id || sending) return;

    stopSpeaking();
    // Last input type decides reply mode: mic -> Voice Mode ON, typed -> Voice Mode OFF
    const nextVoiceMode = Boolean(viaVoice);
    setVoiceMode(nextVoiceMode);

    const optimisticMsg = {
      sender: "customer",
      text,
      via_voice: viaVoice,
      time: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticMsg]);
    setInput("");
    setSending(true);
    setVoiceState("processing");
    setError("");

    try {
      const data = await sendCustomerMessage(conversation._id, text, viaVoice);
      if (data.conversation) {
        const updatedMsgs = data.conversation.messages || [];
        setConversation(data.conversation);
        setMessages(updatedMsgs);

        // Trigger TTS ONLY if voiceMode is true and not muted (never in text mode)
        const newAgentReplies = (data.messages || []).filter((m) => m.sender === "agent");
        lastSpokenCountRef.current = updatedMsgs.length;
        if (
          nextVoiceMode &&
          !voiceMuted &&
          newAgentReplies.length > 0 &&
          !data.conversation.human_takeover
        ) {
          speakAgentReply(
            newAgentReplies[newAgentReplies.length - 1].text,
            data.conversation.language,
            updatedMsgs.length - 1
          );
        } else {
          setVoiceState("idle");
        }
      } else {
        setVoiceState("idle");
      }
    } catch (err) {
      setError(err.response?.data?.error || "Failed to send message. Please try again.");
      setVoiceState("idle");
    } finally {
      setSending(false);
    }
  };

  const handleSend = async (e) => {
    e.preventDefault();
    await sendTextMessage(input, false);
  };

  const handleMicToggle = () => {
    if (!SpeechRecognitionAPI || isOptedOut || loading || sending || !conversation) return;

    // If agent is speaking, stop speaking first
    if (isSpeakingRef.current) {
      stopSpeaking();
    }

    // Tap mic while listening -> manual stop, keep transcript in input for editing
    if (voiceState === "listening" && recognitionRef.current) {
      manualStopRef.current = true;
      recognitionRef.current.stop();
      setVoiceState("idle");
      return;
    }

    setVoiceNotice("");
    setError("");
    manualStopRef.current = false;
    finalTranscriptRef.current = "";

    const recognition = new SpeechRecognitionAPI();
    recognition.lang = speechLang;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    recognition.continuous = false;

    recognition.onstart = () => {
      setVoiceState("listening");
    };

    recognition.onresult = (event) => {
      // Ignore any transcript that arrives while agent is speaking
      if (isSpeakingRef.current) return;

      let interim = "";
      let finalChunk = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const res = event.results[i];
        if (res.isFinal) {
          finalChunk += res[0].transcript;
        } else {
          interim += res[0].transcript;
        }
      }
      if (finalChunk) {
        finalTranscriptRef.current = `${finalTranscriptRef.current} ${finalChunk}`.trim();
      }
      const display = `${finalTranscriptRef.current} ${interim}`.trim();
      if (display) {
        setInput(display);
      }
    };

    recognition.onerror = (event) => {
      const code = event.error;
      if (code === "not-allowed" || code === "service-not-allowed") {
        setVoiceNotice("Microphone permission denied. Click the lock icon in your browser address bar to allow microphone access.");
      } else if (code === "no-speech") {
        setVoiceNotice("No speech heard. Please tap the mic and speak clearly.");
      } else if (code === "network") {
        setVoiceNotice("Speech recognition network error. You can type your message below.");
      } else if (code === "language-not-supported") {
        setVoiceNotice(`Speech recognition for ${speechLang} is not supported on this browser.`);
      } else if (code !== "aborted") {
        setVoiceNotice("Could not capture voice. Please try again or type your message.");
      }
      setVoiceState("idle");
    };

    recognition.onend = () => {
      recognitionRef.current = null;
      const spoken = finalTranscriptRef.current.trim();
      if (!manualStopRef.current && spoken && !isSpeakingRef.current) {
        sendTextMessage(spoken, true);
      } else {
        setVoiceState("idle");
      }
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch {
      setVoiceNotice("Could not start microphone. Please try again.");
      setVoiceState("idle");
    }
  };

  return (
    <div
      className="min-h-screen bg-black flex items-center justify-center sm:p-4"
      style={{
        backgroundImage:
          "linear-gradient(to right, rgba(255, 255, 255, 0.07) 1px, transparent 1px), linear-gradient(to bottom, rgba(255, 255, 255, 0.07) 1px, transparent 1px)",
        backgroundSize: "48px 48px",
      }}
    >
      <div className="w-full max-w-md h-screen sm:h-[88vh] bg-[#efeae2] sm:rounded-2xl shadow-2xl overflow-hidden flex flex-col border border-white/15">
        {/* WhatsApp-style Header */}
        <header className="bg-[#075e54] text-white px-4 py-3 flex items-center justify-between shrink-0 gap-2">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-10 h-10 rounded-full bg-emerald-700 flex items-center justify-center shrink-0">
              <Package className="w-5 h-5 text-white" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <h1 className="font-semibold text-sm truncate">Delhivery Support</h1>
                <ShieldCheck className="w-4 h-4 text-emerald-300 shrink-0" />
              </div>
              <p className="text-xs text-emerald-100 truncate">
                AWB: {awb} {conversation?.brand ? `• ${conversation.brand}` : ""}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {voiceState === "speaking" && (
              <button
                type="button"
                onClick={stopSpeaking}
                className="inline-flex items-center gap-1 text-[11px] font-medium bg-rose-600 hover:bg-rose-700 text-white px-2 py-1 rounded-full"
                title="Stop speaking"
              >
                <Square className="w-3 h-3 fill-current" />
                Stop
              </button>
            )}
            <button
              type="button"
              onClick={handleNewChat}
              disabled={creatingNew}
              className="inline-flex items-center gap-1 text-[11px] font-medium bg-emerald-700 hover:bg-emerald-800 disabled:opacity-60 text-white px-2.5 py-1 rounded-full transition-colors cursor-pointer"
              title="Start a fresh order chat"
            >
              {creatingNew ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <MessageSquarePlus className="w-3 h-3" />
              )}
              New Chat
            </button>
            <button
              type="button"
              onClick={() => {
                if (!voiceMuted) stopSpeaking();
                setVoiceMuted((m) => !m);
              }}
              className="p-1.5 rounded-full hover:bg-emerald-800 text-emerald-100"
              title={voiceMuted ? "Unmute agent voice" : "Mute agent voice"}
              aria-label={voiceMuted ? "Unmute agent voice" : "Mute agent voice"}
            >
              {voiceMuted ? <VolumeX className="w-4 h-4" /> : <Volume2 className="w-4 h-4" />}
            </button>
            {isHumanTakeover && (
              <span className="text-[11px] font-medium bg-amber-400 text-slate-900 px-2 py-0.5 rounded-full">
                Ops Agent
              </span>
            )}
          </div>
        </header>

        {/* Order Context Strip (auto-detected language) */}
        {conversation && (
          <div className="bg-white/95 border-b border-slate-200 px-3.5 py-2 text-xs text-slate-600 flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 truncate">
              <span>
                COD: <strong className="text-slate-900">₹{conversation.cod_amount || 0}</strong>
              </span>
              <span className="text-slate-300">|</span>
              <span className="capitalize truncate">
                <strong className="text-slate-900">{conversation.status?.replace("_", " ")}</strong>
              </span>
            </div>
            <span className="text-[11px] font-medium uppercase tracking-wide text-emerald-700 bg-emerald-50 border border-emerald-200 px-2 py-0.5 rounded-full shrink-0">
              {conversation.language || "en"}
            </span>
          </div>
        )}

        {/* Voice Status / Browser Support Banner */}
        {!SpeechRecognitionAPI && (
          <div className="bg-amber-50 border-b border-amber-200 px-3 py-1.5 text-[11px] text-amber-800 shrink-0">
            Voice works in Chrome. You can type your message here.
          </div>
        )}

        {voiceState !== "idle" && (
          <div
            className={`px-3 py-1.5 text-xs font-medium flex items-center justify-between shrink-0 border-b ${
              voiceState === "listening"
                ? "bg-rose-50 text-rose-700 border-rose-200"
                : voiceState === "speaking"
                ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                : "bg-sky-50 text-sky-700 border-sky-200"
            }`}
          >
            <span>
              {voiceState === "listening" && "Listening... (tap mic again to stop & edit)"}
              {voiceState === "processing" && "Processing your message..."}
              {voiceState === "speaking" && "Agent speaking..."}
            </span>
          </div>
        )}

        {/* Messages Area */}
        <main ref={chatContainerRef} className="flex-1 min-h-0 overflow-y-auto px-3 py-4 space-y-2.5">
          {loading && (
            <div className="text-center text-xs text-slate-500 py-8">
              Loading conversation...
            </div>
          )}

          {error && (
            <div className="bg-red-50 border border-red-200 text-red-700 text-xs rounded-lg px-3 py-2">
              {error}
            </div>
          )}

          {voiceNotice && (
            <div className="bg-amber-50 border border-amber-200 text-amber-800 text-xs rounded-lg px-3 py-2">
              {voiceNotice}
            </div>
          )}

          {!loading &&
            messages.map((msg, idx) => {
              const isCustomer = msg.sender === "customer";
              const isOps = msg.sender === "ops";
              return (
                <div
                  key={idx}
                  className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[82%] rounded-2xl px-3.5 py-2 shadow-sm text-sm leading-relaxed ${
                      isCustomer
                        ? "bg-[#d9fdd3] text-slate-900 rounded-tr-sm"
                        : isOps
                        ? "bg-amber-50 border border-amber-200 text-slate-900 rounded-tl-sm"
                        : "bg-white text-slate-900 rounded-tl-sm"
                    }`}
                  >
                    {isOps && (
                      <div className="text-[10px] font-semibold text-amber-700 uppercase tracking-wide mb-0.5">
                        Support Executive
                      </div>
                    )}
                    <p className="whitespace-pre-wrap break-words">{msg.text}</p>
                    <div className="flex items-center justify-between gap-2 mt-1 text-[10px] text-slate-500">
                      {!isCustomer && !isOps && typeof window !== "undefined" && window.speechSynthesis ? (
                        <button
                          type="button"
                          onClick={() => {
                            if (voiceState === "speaking" && speakingMsgIdx === idx) {
                              stopSpeaking();
                            } else {
                              speakAgentReply(msg.text, conversation?.language, idx);
                            }
                          }}
                          className={`inline-flex items-center gap-1 text-[10px] font-medium transition-colors ${
                            voiceState === "speaking" && speakingMsgIdx === idx
                              ? "text-rose-600 hover:text-rose-800"
                              : "text-emerald-700 hover:text-emerald-900"
                          }`}
                          title={
                            voiceState === "speaking" && speakingMsgIdx === idx
                              ? "Stop speaking"
                              : "Speak this message"
                          }
                          aria-label={
                            voiceState === "speaking" && speakingMsgIdx === idx
                              ? "Stop speaking"
                              : "Speak this message"
                          }
                        >
                          {voiceState === "speaking" && speakingMsgIdx === idx ? (
                            <>
                              <Square className="w-2.5 h-2.5 fill-current" />
                              Stop
                            </>
                          ) : (
                            <>
                              <Volume2 className="w-3 h-3" />
                              Listen
                            </>
                          )}
                        </button>
                      ) : (
                        <span />
                      )}
                      <div className="flex items-center gap-1.5">
                        {msg.via_voice && (
                          <span className="inline-flex items-center gap-0.5 text-[10px] font-medium text-emerald-800 bg-emerald-100/80 px-1.5 py-0.2 rounded">
                            <Mic className="w-2.5 h-2.5" />
                            Voice
                          </span>
                        )}
                        <span>{formatTime(msg.time)}</span>
                        {isCustomer && <CheckCheck className="w-3.5 h-3.5 text-sky-600" />}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}

          {sending && <TypingBubble />}
          <div ref={bottomRef} />
        </main>

        {/* Input Bar with Mic Button */}
        <footer className="bg-[#f0f2f5] px-3 py-2.5 border-t border-slate-200 shrink-0">
          {isOptedOut ? (
            <div className="text-center text-xs text-slate-500 py-2">
              You have opted out of automated delivery messages.
            </div>
          ) : (
            <form onSubmit={handleSend} className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleMicToggle}
                disabled={!SpeechRecognitionAPI || loading || sending || !conversation}
                aria-label={voiceState === "listening" ? "Stop listening" : "Speak message"}
                title={
                  !SpeechRecognitionAPI
                    ? "Voice works in Chrome"
                    : voiceState === "listening"
                    ? "Tap to stop & edit"
                    : "Tap to speak"
                }
                className={`w-11 h-11 rounded-full flex items-center justify-center shrink-0 transition-colors ${
                  voiceState === "listening"
                    ? "bg-rose-600 text-white animate-pulse"
                    : "bg-white border border-slate-300 text-slate-700 hover:bg-slate-100 disabled:opacity-40"
                }`}
              >
                {SpeechRecognitionAPI ? <Mic className="w-5 h-5" /> : <MicOff className="w-5 h-5" />}
              </button>

              <input
                type="text"
                value={input}
                onChange={(e) => {
                  if (isSpeakingRef.current) stopSpeaking();
                  setInput(e.target.value);
                }}
                placeholder={voiceState === "listening" ? "Listening..." : "Type or tap mic to speak..."}
                disabled={loading || sending || !conversation}
                className="flex-1 bg-white border border-slate-300 rounded-full px-4 py-2.5 text-sm text-slate-900 placeholder-slate-400 focus:outline-none focus:border-emerald-600 disabled:opacity-60"
              />
              <button
                type="submit"
                disabled={!input.trim() || sending || loading || !conversation}
                aria-label="Send message"
                className="w-11 h-11 rounded-full bg-[#075e54] text-white flex items-center justify-center hover:bg-emerald-800 disabled:opacity-40 transition-colors shrink-0"
              >
                <Send className="w-4 h-4" />
              </button>
            </form>
          )}
        </footer>
      </div>
    </div>
  );
}
