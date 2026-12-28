import "./styles/main.css";
import "./styles/aiFloat.css";
import "./styles/kronosEval.css";
import "./styles/deliveryReview.css";
import { initDashboardCore } from "./legacy/dashboardCore.js";
import { initAiFloatAssistant } from "./modules/aiFloatAssistant";
import { initKronosEvalPanel } from "./modules/kronosEvalPanel";
import { initDeliveryReviewPanel } from "./modules/deliveryReviewPanel";

const bridge = initDashboardCore();
initAiFloatAssistant(bridge);
initKronosEvalPanel(bridge);
initDeliveryReviewPanel(bridge);
