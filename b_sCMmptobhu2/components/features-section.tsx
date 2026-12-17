"use client"

import { motion, type Variants } from "framer-motion"
import { Shield, Brain, TrendingUp, Zap, Activity, Target } from "lucide-react"

const agentNodes = [
  { label: "Profile", x: 8, y: 50 },
  { label: "Constraints", x: 21, y: 25 },
  { label: "Exercises", x: 34, y: 50 },
  { label: "Schedule", x: 47, y: 25 },
  { label: "Progression", x: 60, y: 50 },
  { label: "Risk", x: 73, y: 25 },
  { label: "Explanation", x: 86, y: 50 },
  { label: "Export", x: 99, y: 25 },
]

const connections = [
  [0, 1], [1, 2], [2, 3], [3, 4], [4, 5], [5, 6], [6, 7],
]

function PipelineAnimation() {
  return (
    <div className="relative h-48 w-full overflow-hidden sm:h-56">
      <svg
        viewBox="0 0 110 80"
        className="h-full w-full"
        preserveAspectRatio="xMidYMid meet"
      >
        {/* Connection lines */}
        {connections.map(([from, to], i) => {
          const f = agentNodes[from]
          const t = agentNodes[to]
          return (
            <g key={`line-${i}`}>
              <line
                x1={f.x}
                y1={f.y}
                x2={t.x}
                y2={t.y}
                stroke="#222"
                strokeWidth="0.5"
              />
              <motion.line
                x1={f.x}
                y1={f.y}
                x2={t.x}
                y2={t.y}
                stroke="#00C48C"
                strokeWidth="0.5"
                strokeDasharray="3 6"
                initial={{ strokeDashoffset: 9 }}
                animate={{ strokeDashoffset: 0 }}
                transition={{
                  duration: 1.5,
                  repeat: Infinity,
                  ease: "linear",
                  delay: i * 0.15,
                }}
              />
            </g>
          )
        })}

        {/* Nodes */}
        {agentNodes.map((node, i) => (
          <motion.g
            key={node.label}
            initial={{ opacity: 0, scale: 0 }}
            whileInView={{ opacity: 1, scale: 1 }}
            transition={{ delay: i * 0.08, duration: 0.5 }}
            viewport={{ once: true }}
          >
            <circle
              cx={node.x}
              cy={node.y}
              r="4"
              fill="#111"
              stroke="#00C48C"
              strokeWidth="0.6"
            />
            <motion.circle
              cx={node.x}
              cy={node.y}
              r="4"
              fill="transparent"
              stroke="#00C48C"
              strokeWidth="0.3"
              initial={{ r: 4 }}
              animate={{ r: 7, opacity: [0.4, 0] }}
              transition={{
                duration: 2,
                repeat: Infinity,
                delay: i * 0.2,
              }}
            />
            <text
              x={node.x}
              y={node.y + 9}
              textAnchor="middle"
              fill="#888"
              fontSize="2.8"
              fontFamily="sans-serif"
            >
              {node.label}
            </text>
          </motion.g>
        ))}
      </svg>
    </div>
  )
}

const containerVariants = {
  hidden: {},
  visible: {
    transition: {
      staggerChildren: 0.15,
    },
  },
}

const cardVariants: Variants = {
  hidden: { opacity: 0, y: 40 },
  visible: {
    opacity: 1,
    y: 0,
    transition: { duration: 0.7, ease: [0.22, 1, 0.36, 1] },
  },
}

export function FeaturesSection() {
  return (
    <section className="relative bg-background px-6 py-32">
      <div className="mx-auto max-w-6xl">
        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8 }}
          viewport={{ once: true }}
          className="mb-16 text-center"
        >
          <p className="mb-4 text-sm font-medium tracking-wider text-primary uppercase">
            How it works
          </p>
          <h2 className="font-heading text-4xl font-bold tracking-tight text-foreground sm:text-5xl text-balance">
            A plan with visible reasoning
          </h2>
        </motion.div>

        <motion.div
          variants={containerVariants}
          initial="hidden"
          whileInView="visible"
          viewport={{ once: true, margin: "-100px" }}
          className="grid grid-cols-1 gap-4 lg:grid-cols-3 lg:grid-rows-2"
        >
          {/* Large card — sequential planning workflow */}
          <motion.div
            variants={cardVariants}
            className="group relative col-span-1 row-span-2 overflow-hidden rounded-2xl border border-border bg-card p-8 transition-all duration-500 hover:border-primary/30 hover:shadow-[0_0_60px_rgba(0,196,140,0.06)] lg:col-span-2"
          >
            <div className="absolute inset-0 bg-gradient-to-br from-primary/[0.03] to-transparent opacity-0 transition-opacity duration-500 group-hover:opacity-100" />
            <div className="relative z-10">
              <div className="mb-4 inline-flex items-center justify-center rounded-xl border border-border bg-secondary p-3">
                <Shield className="h-5 w-5 text-primary" />
              </div>
              <h3 className="font-heading mb-2 text-2xl font-bold text-foreground">
                Planning and Risk Review
              </h3>
              <p className="mb-8 max-w-md leading-relaxed text-muted-foreground">
                Eight stages run in sequence. The risk assessment can send a plan back for exercise selection within a retry limit. Unresolved concerns remain visible for review.
              </p>
              <PipelineAnimation />
            </div>
          </motion.div>

          {/* Small card — 8 Specialized Agents */}
          <motion.div
            variants={cardVariants}
            className="group relative overflow-hidden rounded-2xl border border-border bg-card p-8 transition-all duration-500 hover:border-primary/30 hover:shadow-[0_0_60px_rgba(0,196,140,0.06)]"
          >
            <div className="absolute inset-0 bg-gradient-to-br from-primary/[0.03] to-transparent opacity-0 transition-opacity duration-500 group-hover:opacity-100" />
            <div className="relative z-10">
              <div className="mb-4 inline-flex items-center justify-center rounded-xl border border-border bg-secondary p-3">
                <Brain className="h-5 w-5 text-primary" />
              </div>
              <h3 className="font-heading mb-2 text-xl font-bold text-foreground">
                8 Specialized Agents
              </h3>
              <p className="leading-relaxed text-muted-foreground">
                Each stage has a defined task, from reading your profile to saving the plan. The workflow combines exercise-catalog rules with optional language-model assistance.
              </p>
              <div className="mt-6 flex flex-wrap gap-2">
                {["Profile", "Constraints", "Exercises", "Schedule", "Progression", "Risk", "Explanation", "Export"].map(
                  (agent) => (
                    <span
                      key={agent}
                      className="rounded-full border border-border bg-secondary/50 px-3 py-1 text-xs text-muted-foreground"
                    >
                      {agent}
                    </span>
                  )
                )}
              </div>
            </div>
          </motion.div>

          {/* Small card — Week-by-week Progression */}
          <motion.div
            variants={cardVariants}
            className="group relative overflow-hidden rounded-2xl border border-border bg-card p-8 transition-all duration-500 hover:border-primary/30 hover:shadow-[0_0_60px_rgba(0,196,140,0.06)]"
          >
            <div className="absolute inset-0 bg-gradient-to-br from-primary/[0.03] to-transparent opacity-0 transition-opacity duration-500 group-hover:opacity-100" />
            <div className="relative z-10">
              <div className="mb-4 inline-flex items-center justify-center rounded-xl border border-border bg-secondary p-3">
                <TrendingUp className="h-5 w-5 text-primary" />
              </div>
              <h3 className="font-heading mb-2 text-xl font-bold text-foreground">
                Week-by-week Progression
              </h3>
              <p className="leading-relaxed text-muted-foreground">
                A predefined four-week cycle adjusts repetitions, effort and deloads in the schedule. Session feedback is stored for review and does not automatically update later plans.
              </p>
              <div className="mt-6 grid grid-cols-2 gap-2 text-xs">
                {["Week 1: Base", "Week 2: Build", "Week 3: Build", "Week 4: Deload"].map((week) => (
                  <span key={week} className="rounded-md border border-border bg-secondary/50 p-2 text-muted-foreground">{week}</span>
                ))}
              </div>
            </div>
          </motion.div>
        </motion.div>

        {/* Secondary features row */}
        <motion.div
          variants={containerVariants}
          initial="hidden"
          whileInView="visible"
          viewport={{ once: true, margin: "-100px" }}
          className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-3"
        >
          {[
            {
              icon: Zap,
              title: "Visible Progress",
              desc: "Follow each stage as it runs. Generation time depends on the model, hardware and any risk-review retries.",
            },
            {
              icon: Activity,
              title: "Constraint Checks",
              desc: "Reported conditions inform catalog filtering and automated checks. Review the findings and references before following the plan.",
            },
            {
              icon: Target,
              title: "Profile-Based Selection",
              desc: "Goals, experience and available equipment guide exercise selection. Duration values are estimates, not measured session times.",
            },
          ].map((feature) => (
            <motion.div
              key={feature.title}
              variants={cardVariants}
              className="group relative overflow-hidden rounded-2xl border border-border bg-card p-6 transition-all duration-500 hover:border-primary/30 hover:shadow-[0_0_60px_rgba(0,196,140,0.06)]"
            >
              <div className="absolute inset-0 bg-gradient-to-br from-primary/[0.03] to-transparent opacity-0 transition-opacity duration-500 group-hover:opacity-100" />
              <div className="relative z-10">
                <div className="mb-3 inline-flex items-center justify-center rounded-xl border border-border bg-secondary p-2.5">
                  <feature.icon className="h-4 w-4 text-primary" />
                </div>
                <h3 className="font-heading mb-1.5 text-base font-bold text-foreground">
                  {feature.title}
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  {feature.desc}
                </p>
              </div>
            </motion.div>
          ))}
        </motion.div>
      </div>
    </section>
  )
}
