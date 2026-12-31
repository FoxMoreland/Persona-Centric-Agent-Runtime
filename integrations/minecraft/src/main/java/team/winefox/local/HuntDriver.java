package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.ai.behavior.EntityTracker;
import net.minecraft.world.entity.ai.memory.MemoryModuleType;
import net.minecraft.world.entity.ai.memory.WalkTarget;
import net.minecraft.world.entity.animal.Animal;
import net.minecraft.world.item.SwordItem;
import net.minecraft.world.item.AxeItem;
import net.minecraft.world.phys.Vec3;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.entity.living.LivingDeathEvent;
import net.neoforged.neoforge.event.entity.living.LivingIncomingDamageEvent;

import java.util.Comparator;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;

/** The server owns movement, attacks and the local death outbox. Only the I/O worker talks to PCAR. */
public final class HuntDriver {
    private static final String OUTBOX="winefox_local.hunt.pending";
    private static final int RADIUS=64;
    private static volatile EntityMaid moving;
    private static volatile String label="";
    private record Order(String controller,String epoch,String binding,int generation,
                         String id,int revision,String animal,int goal,int done,long expires) {}
    private record Report(String id,int revision,String phase) {}
    private volatile Order incoming;
    private volatile Report current;
    private final ConcurrentLinkedQueue<JsonObject> deaths=new ConcurrentLinkedQueue<>();
    private final ConcurrentLinkedQueue<String> receipts=new ConcurrentLinkedQueue<>();
    private final Map<UUID,Long> avoid=new HashMap<>();
    private EntityMaid loaded;
    private Animal victim,striking;
    private boolean fatal;
    private int strikes;
    private long nextHit,nextSearch,lastAdvance,lastPath;
    private double travel;
    private Vec3 last,mark;
    private String executing="";
    private String targetKind="";

    HuntDriver(){
        NeoForge.EVENT_BUS.addListener(EventPriority.HIGHEST,this::protect);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::onDeath);
    }

    public static boolean hasPath(EntityMaid maid){return maid!=null && moving==maid;}
    static String progress(){return label;}
    void disconnect(){incoming=null;label="";}
    void end(){
        disengage();
        loaded=null;
        current=null;
        deaths.clear();
        receipts.clear();
        executing="";
        avoid.clear();
        nearby=null;
        nextHit=nextSearch=lastPath=0;
        disconnect();
    }

    void describe(JsonObject args,LocalWire w,JsonObject view){
        JsonObject event=deaths.peek();
        if(event!=null && w.binding.equals(event.get("binding").getAsString()) &&
                event.get("tick").getAsLong()<=view.get("game_time").getAsLong())
            args.add("kill",event);
        Report status=current;
        if(status!=null){
            JsonObject x=new JsonObject();
            x.addProperty("id",status.id());
            x.addProperty("revision",status.revision());
            x.addProperty("phase",status.phase());
            args.add("hunt_status",x);
        }
    }

    void receive(LocalWire w,String epoch,JsonObject response,long began){
        Order next=null;
        if(response.has("hunt")){
            JsonObject h=response.getAsJsonObject("hunt");
            String type=h.get("animal").getAsString();
            int done=h.get("done").getAsInt(),goal=h.get("goal").getAsInt();
            if((type.equals("cow")||type.equals("sheep")||type.equals("either"))&&done>=0&&done<goal&&goal<=16){
                next=new Order(w.controller,epoch,w.binding,h.get("generation").getAsInt(),
                        h.get("id").getAsString(),h.get("revision").getAsInt(),type,goal,done,
                        began+850_000_000L);
            }
        }
        incoming=next;
        label=response.has("work_progress")?response.getAsJsonObject("work_progress").get("label").getAsString():
            response.has("progress")?display(response.getAsJsonObject("progress")):
            w.community && !w.orders ? "更多工作委托需要 PCAR 2.2.0 工作台" : "";
        if(response.has("counted"))receipts.add(response.get("counted").getAsString());
        if(response.has("retired"))receipts.add(response.get("retired").getAsString());
    }

    private static String display(JsonObject data){
        String what=switch(data.get("animal").getAsString()){
            case "cow"->"牛"; case "sheep"->"羊"; default->"牛羊";
        };
        String phase=switch(data.get("status").getAsString()){
            case "paused"->"暂停中";case "cancelled"->"已取消";case "completed"->"已完成";
            default->switch(data.get("phase").getAsString()){
                case "no_target"->"附近没找到";
                case "no_path","out_of_reach","stuck"->"正在找路";
                case "no_weapon"->"缺少近战武器";
                case "sleeping"->"休息中";
                case "sitting"->"坐着等候";
                case "in_menu"->"等背包关闭";
                case "occupied","unsafe"->"等候中";
                case "approaching"->"赶路中";
                case "attacking"->"追猎中";
                default->"寻找中";
            };
        };
        return what+"  "+data.get("done").getAsInt()+" / "+data.get("goal").getAsInt()+"  ·  "+phase;
    }

    private static String kind(Animal a){
        if(a.getType()==EntityType.COW)return "cow";
        if(a.getType()==EntityType.SHEEP)return "sheep";
        return "";
    }

    private boolean eligible(Animal a,ServerPlayer owner,String want){
        if(a==null||a.isRemoved()||!a.isAlive()||a.isDeadOrDying()||a.isInvulnerable()
                ||a.hasCustomName()||a.isBaby()||a.isLeashed()||a.isPassenger()||a.isVehicle()
                ||a.isInLove()||a.isAlliedTo(owner)||!a.getTags().isEmpty())return false;
        if(owner.level()!=a.level()||owner.distanceToSqr(a)>RADIUS*RADIUS||
                !owner.serverLevel().isPositionEntityTicking(a.blockPosition()))return false;
        String type=kind(a);
        return !type.isEmpty() && (want.equals("either")||want.equals(type));
    }

    void sample(EntityMaid maid,ServerPlayer player,JsonObject snapshot){
        if(nearby==null || maid.tickCount-lastSurvey>=20 || lastSurvey>maid.tickCount){
            lastSurvey=maid.tickCount;
            int cows=0,sheep=0;
            for(Animal a:player.serverLevel().getEntitiesOfClass(Animal.class,player.getBoundingBox().inflate(RADIUS,8,RADIUS),
                    a->eligible(a,player,"either"))){
                if(a.getType()==EntityType.COW)cows++;else sheep++;
            }
            JsonObject scene=new JsonObject();
            scene.addProperty("cow",cows);scene.addProperty("sheep",sheep);
            nearby=scene;
        }
        snapshot.add("nearby",nearby);
    }
    private JsonObject nearby;
    private int lastSurvey;

    private void persist(EntityMaid maid){
        if(deaths.isEmpty()){maid.getPersistentData().remove(OUTBOX);return;}
        JsonArray events=new JsonArray();
        deaths.forEach(events::add);
        maid.getPersistentData().putString(OUTBOX,LocalWire.GSON.toJson(events));
    }

    private void restore(EntityMaid m,LocalWire w){
        if(loaded!=m){
            disengage();
            loaded=m;
            String saved=m.getPersistentData().getString(OUTBOX);
            if(!saved.isBlank()){
                for(JsonElement x:JsonParser.parseString(saved).getAsJsonArray()){
                    JsonObject e=x.getAsJsonObject();
                    if(e.get("binding").getAsString().equals(w.binding)&&
                            deaths.stream().noneMatch(r->r.get("victim").equals(e.get("victim"))))
                        deaths.add(e);
                }
            }
        }
        for(String ack;(ack=receipts.poll())!=null;){
            final String id=ack;
            if(deaths.removeIf(e->e.get("victim").getAsString().equals(id)))persist(m);
        }
    }

    private void phase(Order order,String phase){
        current=new Report(order.id(),order.revision(),phase);
    }

    private void releasePath(){
        EntityMaid maid=moving;
        moving=null;
        if(maid==null||maid.isRemoved())return;
        var brain=maid.getBrain();
        var walk=brain.getMemory(MemoryModuleType.WALK_TARGET);
        if(walk.isPresent() && walk.get().getTarget() instanceof EntityTracker tracker && tracker.getEntity()==victim)
            brain.eraseMemory(MemoryModuleType.WALK_TARGET);
        var look=brain.getMemory(MemoryModuleType.LOOK_TARGET);
        if(look.isPresent()&&look.get() instanceof EntityTracker tracker && tracker.getEntity()==victim)
            brain.eraseMemory(MemoryModuleType.LOOK_TARGET);
        maid.getNavigation().stop();
    }

    private void disengage(){
        releasePath();
        victim=null;
        last=mark=null;
        strikes=0;
        travel=0;
    }

    private void protect(LivingIncomingDamageEvent event){
        if(striking!=null && event.getSource().getEntity()==moving && event.getEntity()!=striking)
            event.setCanceled(true);
    }
    private void onDeath(LivingDeathEvent event){
        if(striking!=null && event.getEntity()==striking && event.getSource().getEntity()==moving
                && event.getSource().getDirectEntity()==moving && !event.isCanceled())fatal=true;
    }

    private boolean allowed(Order o,LocalWire w,WineFoxLocal.Session session,int generation){
        return o!=null && o==incoming && w!=null && o.controller().equals(w.controller) &&
                o.binding().equals(w.binding)&&o.epoch().equals(session.epoch()) &&
                generation==o.generation()&&System.nanoTime()<o.expires();
    }

    void tick(LocalWire w,WineFoxLocal.Session s,WineFoxLocal.Target target,int generation,boolean paused){
        EntityMaid m=target.maid();
        ServerPlayer player=target.player();
        if(m==null||player==null||paused){disengage();return;}
        restore(m,w);
        Order o=incoming;
        if(!allowed(o,w,s,generation)){disengage();current=null;return;}
        ServerLevel level=player.serverLevel();
        long tick=level.getGameTime();
        if(!executing.equals(o.id()) || !targetKind.equals(o.animal())){
            disengage();avoid.clear();executing=o.id();targetKind=o.animal();nextSearch=0;
        }
        if(!deaths.isEmpty()){phase(o,"resting");return;}
        if(tick<nextSearch)return;
        if(!m.canBrainMoving() || m.guiOpening || m.getTarget()!=null ||
                m.isHomeModeEnable() || m.distanceToSqr(player)>72*72){
            disengage();
            phase(o,m.guiOpening?"in_menu":m.isSleeping()?"sleeping":m.isMaidInSittingPose()?"sitting":"occupied");
            return;
        }
        var item=m.getMainHandItem().getItem();
        if(!(item instanceof SwordItem||item instanceof AxeItem)){
            disengage();phase(o,"no_weapon");return;
        }
        if(!eligible(victim,player,o.animal())){
            disengage();
            avoid.entrySet().removeIf(e->e.getValue()<tick);
            victim=level.getEntitiesOfClass(Animal.class,player.getBoundingBox().inflate(RADIUS,8,RADIUS),
                    a->!avoid.containsKey(a.getUUID())&&eligible(a,player,o.animal()))
                    .stream().min(Comparator.comparingDouble(a->m.distanceToSqr(a))).orElse(null);
            if(victim==null){
                phase(o,avoid.isEmpty()?"no_target":"no_path");
                nextSearch=tick+20;return;
            }
            lastAdvance=tick;
            lastPath=0;
            mark=last=m.position();
        }
        moving=m;
        if(last!=null)travel+=m.position().distanceTo(last);
        last=m.position();
        if(mark==null||m.position().distanceToSqr(mark)>1){mark=last;lastAdvance=tick;}
        if(tick-lastAdvance>120||strikes>=18){
            avoid.put(victim.getUUID(),tick+240);disengage();phase(o,"stuck");return;
        }
        var brain=m.getBrain();
        brain.setMemory(MemoryModuleType.LOOK_TARGET,new EntityTracker(victim,true));
        m.getLookControl().setLookAt(victim,35,35);
        if(!m.isWithinMeleeAttackRange(victim)||!m.hasLineOfSight(victim)){
            phase(o,"approaching");
            if(tick-lastPath>=8 || m.getNavigation().isDone()){
                brain.setMemory(MemoryModuleType.WALK_TARGET,new WalkTarget(victim,1.0f,1));
                if(m.distanceToSqr(victim)>14*14){
                    Vec3 next=m.position().add(victim.position().subtract(m.position()).normalize().scale(12));
                    m.getNavigation().moveTo(next.x,next.y,next.z,1.0);
                }else m.getNavigation().moveTo(victim,1.0);
                lastPath=tick;
            }
            return;
        }
        phase(o,"attacking");
        m.getNavigation().stop();
        if(tick<nextHit||!eligible(victim,player,o.animal()) || !allowed(o,w,s,generation))return;
        nextHit=tick+18;
        strikes++;
        striking=victim;
        fatal=false;
        try{
            m.swing(InteractionHand.MAIN_HAND);
            if(victim.isAlive())m.doHurtTarget(victim);
        }
        finally{striking=null;}
        if(fatal&&victim.isDeadOrDying()){
            nearby=null;
            JsonObject e=new JsonObject();
            e.addProperty("binding",w.binding);e.addProperty("maid",w.maid.toString());
            e.addProperty("epoch",s.epoch());e.addProperty("generation",generation);
            e.addProperty("task",o.id());e.addProperty("revision",o.revision());
            e.addProperty("victim",victim.getUUID().toString());
            e.addProperty("kind",kind(victim));e.addProperty("death",true);
            e.addProperty("strikes",strikes);e.addProperty("tick",tick);
            e.addProperty("travel",Math.round(travel*10)/10.0);
            deaths.add(e);
            persist(m);
            PrivateChannel.LOG.info("WineFox hunt death job={} species={} tick={} strikes={} travel={}",
                    o.id(),kind(victim),tick,strikes,Math.round(travel*10)/10.0);
            disengage();nextSearch=tick+24;
            phase(o,"resting");
        }
    }
}
