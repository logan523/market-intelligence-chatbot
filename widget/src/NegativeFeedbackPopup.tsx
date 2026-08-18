import React, { useState } from "react";
import { submitConversationFeedback } from "./api/history";

interface Props {
  conversationId: string;
  onClose: () => void;
}

export const NegativeFeedbackPopup: React.FC<Props> = ({ conversationId, onClose }) => {
  const [rating, setRating] = useState(0);
  const [comment, setComment] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async () => {
    if (rating < 1) return;
    setSubmitting(true);
    await submitConversationFeedback(conversationId, rating, comment || undefined);
    setSubmitted(true);
    setSubmitting(false);
    setTimeout(onClose, 1200);
  };

  if (submitted) {
    return (
      <div className="mc-feedback-overlay" onClick={onClose}>
        <div className="mc-feedback-modal" onClick={(e) => e.stopPropagation()}>
          <div className="mc-feedback-thanks">Thanks for your feedback!</div>
        </div>
      </div>
    );
  }

  return (
    <div className="mc-feedback-overlay" onClick={onClose}>
      <div className="mc-feedback-modal" onClick={(e) => e.stopPropagation()}>
        <div className="mc-feedback-title">How would you rate this?</div>
        <div className="mc-neg-feedback-grid">
          {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((n) => (
            <button
              key={n}
              className={`mc-neg-feedback-num ${n === rating ? "mc-neg-feedback-num--active" : ""}`}
              onClick={() => setRating(n)}
            >
              {n}
            </button>
          ))}
        </div>
        <textarea
          className="mc-feedback-comment"
          placeholder="What could be improved? (optional)"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          rows={3}
          maxLength={500}
        />
        <div className="mc-feedback-actions">
          <button className="mc-feedback-skip" onClick={onClose}>
            Skip
          </button>
          <button
            className="mc-feedback-submit"
            onClick={handleSubmit}
            disabled={rating < 1 || submitting}
          >
            {submitting ? "Sending..." : "Submit"}
          </button>
        </div>
      </div>
    </div>
  );
};
