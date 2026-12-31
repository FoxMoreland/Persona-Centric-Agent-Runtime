package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.api.task.IAttackTask;
import com.github.tartaricacid.touhoulittlemaid.api.task.IMaidTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.ai.memory.MemoryModuleType;
import net.minecraft.world.entity.monster.Enemy;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.projectile.Projectile;
import net.minecraft.world.item.ItemStack;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.entity.EntityJoinLevelEvent;
import net.neoforged.neoforge.event.entity.living.LivingDamageEvent;
import net.neoforged.neoforge.event.entity.living.LivingDeathEvent;

import java.util.*;

/** Keep a short emergency separate from a paid-down work goal. */
final class MaidCombat {
    private final MaidWork desk;
    private final Map<UUID,Shot> shots=new LinkedHashMap<>();
    private record Shot(MaidJob job, int expires){}
    private final Set<UUID> defeated=new HashSet<>();
    private LivingEntity threat;
    private LivingEntity subject;
    private IMaidTask returnTo;
    private ItemStack priorItem;
    private int threatUntil;
    private int grace;
    private boolean rescue;
    private boolean allowed;
    private final WorkArts arts;
    private boolean selecting;
    private String emergency="";

    MaidCombat(MaidWork work){
        desk=work;
        arts=new WorkArts(work);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::shot);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::damage);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::death);
    }

    void abortArt(){arts.abort();}
    void forget(){
        arts.detach();
        shots.clear();defeated.clear();subject=null;threat=null;allowed=false;
        rescue=false;emergency="";returnTo=null;priorItem=null;
    }
    void reset(){
        arts.reset();
        subject=null;defeated.clear();
    }
    boolean rescuing(){return rescue;}
    String kind(){return emergency;}
    private void shot(EntityJoinLevelEvent e){
        if(!(e.getLevel() instanceof ServerLevel)||!(e.getEntity() instanceof Projectile p)
                ||e.loadedFromDisk()||desk.maid()==null||p.getOwner()!=desk.maid())return;
        if(shots.size()>=256)shots.remove(shots.keySet().iterator().next());
        shots.put(p.getUUID(),new Shot(!rescue&&desk.active()?desk.order():null,desk.maid().tickCount+600));
    }

    private MaidJob actor(DamageSource cause,LivingEntity victim){
        EntityMaid m=desk.maid();
        if(m==null||m.level()!=victim.level()||cause.getEntity()!=m)return null;
        var source=cause.getDirectEntity();
        if(source instanceof Projectile){
            var origin=shots.get(source.getUUID());
            return origin!=null&&origin.expires>=m.tickCount?origin.job:null;
        }
        return !rescue&&desk.active()?desk.order():null;
    }
    private void damage(LivingDamageEvent.Post e){
        if(!(e.getEntity().level() instanceof ServerLevel)||e.getNewDamage()<=0)return;
        EntityMaid m=desk.maid();
        if(m==null)return;
        var victim=e.getEntity();
        var source=e.getSource().getEntity();
        if(allowed && (victim==m||victim==desk.owner()) && source instanceof LivingEntity a
                && a instanceof Enemy && !a.isAlliedTo(m) && !a.isAlliedTo(desk.owner())
                && a.level()==m.level() && a.distanceToSqr(m)<24*24){
            threat=a;threatUntil=m.tickCount+240;
        }
        var j=actor(e.getSource(),victim);
        if(j!=null && j.fight()&&matches(j.target(),victim)&&j.result().equals("hit"))
            desk.linkedCredit(j,1,"hit",null);
    }
    private void death(LivingDeathEvent e){
        if(!(e.getEntity().level() instanceof ServerLevel)||e.isCanceled())return;
        var victim=e.getEntity();
        MaidJob j=actor(e.getSource(),victim);
        if(j==null||!j.fight()||j.result().equals("hit")||j.wantsArt())return;
        if(matches(j.target(),victim)&&defeated.add(victim.getUUID()))
            desk.linkedCredit(j,1,"kill","kill-"+victim.getUUID());
    }

    static boolean matches(String target,LivingEntity e){
        if(target.equals("auto")||target.equals("hostile"))return e instanceof Enemy;
        return target.equals(MaidField.token(e)) || MaidField.type(e).equals("minecraft:"+target);
    }

    boolean accept(LivingEntity e){
        if(rescue)return e==threat&&emergency.equals("attack");
        var j=desk.order();
        if(j==null||desk.overridden())return true;
        if(j.mode().equals("feed_animal"))return false;
        if(!j.fight())return true;
        if((arts.charging()||j.wantsArt())&&!selecting)return false;
        return desk.active()&&matches(j.target(),e)&&(subject==null||j.goal()!=1||e==subject);
    }

    private boolean validTarget(EntityMaid m,LivingEntity e){
        selecting=true;
        try{return m.canAttack(e);}finally{selecting=false;}
    }
    void focus(){
        var j=desk.order();var m=desk.maid();
        if(!j.fight()||!desk.active()||rescue)return;
        if (m.guiOpening || m.isSleeping() || m.isMaidInSittingPose()
                || m.getScheduleDetail()!=net.minecraft.world.entity.schedule.Activity.WORK) {
            arts.abort();
            return;
        }
        if(subject!=null&&(!subject.isAlive()||subject.isRemoved()||subject.level()!=m.level())){
            if(j.goal()==1&&!defeated.contains(subject.getUUID())){
                arts.abort();desk.suspendTarget(subject.isDeadOrDying()?"not_mine":"lost");return;
            }
            subject=null;
        }
        boolean specific=!Set.of("hostile","auto").contains(j.target());
        if(subject==null){
            var list=m.level().getEntitiesOfClass(LivingEntity.class,m.getBoundingBox().inflate(32),
                  e->e!=m&&e.isAlive()&&matches(j.target(),e)&&m.isWithinRestriction(e.blockPosition())
                          &&validTarget(m,e)&&m.hasLineOfSight(e));
            subject=list.stream().min(Comparator.comparingDouble(m::distanceToSqr)).orElse(null);
        }
        if(subject==null){
            if(specific&&desk.elapsed()>80)desk.phase("unavailable_target");
            else if(j.goal()>0&&desk.elapsed()>180)desk.phase("no_target");
            return;
        }
        if(!m.isWithinRestriction(subject.blockPosition())||!validTarget(m,subject)){
            arts.abort();
            if(specific)desk.suspendTarget("lost");else subject=null;
            return;
        }
        if(j.mode().equals("attack")&&arts.act(subject))return;
        if(specific)m.getBrain().setMemory(MemoryModuleType.ATTACK_TARGET,subject);
    }

    private boolean fire(){
        return desk.maid().isOnFire()||desk.owner().isOnFire();
    }
    private boolean danger(){
        var m=desk.maid();
        return threat!=null&&threat.isAlive()&&!threat.isRemoved()&&threat.level()==m.level()
            &&m.tickCount<=threatUntil&&threat.distanceToSqr(desk.owner())<24*24
            &&m.isWithinRestriction(threat.blockPosition());
    }

    void finish(boolean restore){
        if(!rescue)return;
        rescue=false;emergency="";threat=null;
        if(restore&&desk.maid()!=null&&!desk.maid().isRemoved()&&!desk.overridden()){
            desk.release();
            if(priorItem!=null && !priorItem.isEmpty()){
                MaidField.equip(desk.maid(),s->s==priorItem||ItemStack.isSameItemSameComponents(s,priorItem));
            }
            if(desk.order()==null&&returnTo!=null)desk.unmanaged(returnTo);
            desk.resetCheck();
        }
        returnTo=null;priorItem=null;
    }

    boolean tick(boolean permit){
        var m=desk.maid();
        allowed=permit;
        if(!permit||desk.overridden()||m.guiOpening||m.isSleeping()||m.isMaidInSittingPose()){
            finish(!desk.overridden());threat=null;return false;
        }
        var job=desk.order();
        boolean activeFire=fire()&&(job==null||!job.mode().equals("extinguishing"));
        boolean activeFight=danger()&&(job==null||!job.fight());
        if(!activeFire&&!activeFight){
            if(rescue&&m.tickCount<grace)return true;
            finish(true);return false;
        }
        String wanted=activeFire?"extinguishing":"attack";
        if(!rescue||!wanted.equals(emergency)){
            IMaidTask t=MaidField.find(wanted);
            if(!desk.permitted(t))return false;
            if(activeFight&&!activeFire&&t instanceof IAttackTask attack&&!attack.canAttack(m,threat))return false;
            ItemStack hand=m.getMainHandItem();
            if(t.onFunctionCallSwitch(m)==com.github.tartaricacid.touhoulittlemaid.api.task.FunctionCallSwitchResult.MISSING_REQUIRED_ITEM){
                if(rescue)finish(true);
                return false;
            }
            if(!rescue){priorItem=hand;returnTo=job==null?m.getTask():null;}
            rescue=true;emergency=wanted;
            desk.take(t);
        }
        if(emergency.equals("attack"))m.getBrain().setMemory(MemoryModuleType.ATTACK_TARGET,threat);
        grace=m.tickCount+10;
        return true;
    }
}
